# GOT 待实施清单
> **原位置**：`docs/got_backlog.md`（2026-09-17 文档结构重排移入当前位置）

> **性质**：登记**尚未落地**的修复项、功能项与文档层缺陷，供排期使用。本清单**不含达标判定**，也不排优先级——排期由项目负责人决定。
>
> **基准**：2026-09-14 工作区快照，分支 `fix/mootdx-hq-server-pool`（领先 `main` 7 个提交，未合并）。
> **原文档已归档**至 [`archive/`](archive/)，本清单所有引用均指向该目录。
>
> **配套文档**：[`verification.md`](verification.md)（待验证 / 影子期）、[`archive/README.md`](archive/README.md)（归档索引与已完成清单）。

---

## 0. 边界说明

本清单**只收未实施项**。已实施但**效果待验证**的（如四层"零行为变更"回放红线、同日两跑红线）列在 [`verification.md`](verification.md)，不在本清单。

### 0.1 「未实施」不是一个类别，是六个（2026-09-14 明确）

「未修」这个标签把六种排期含义完全相反的状态压成了一种。本清单此后**一律标处置**，不写「未修」：

| 处置 | 含义 | 排期动作 |
|---|---|---|
| **待退役** | 所属机制在 §6.1 退役清单内，修了也会随删除消解 | **不修**，等 A6 |
| **已改归属** | 改到别处跟踪（如并进 A-P0-8） | 看承接方 |
| **降级口径** | 不修数值，只加口径标注字段 | 低优先 |
| **挂起待查** | 是否需要修本身未决 | 先查 |
| **明确延后** | 确认要修，排下一批 | 排期 |
| **真·待实施** | 未决、未排、无归属 | 排期 |

> **判定标准（新增）**：一条**验收红线只能量已实施的东西**。若它的读数由未实施工作决定，它是 burndown chart 而非验收红线，应收进本清单。
> 按此标准，`R-D1` / `R-D2` / `R2` / `R5` 已从 [`verification.md`](verification.md) 移入本清单（见 §2 / §8 / §9）。

### 0.2 口径提醒

来自 `archive/got_impl_review_0911.md` §6：首轮红线达标总表**已被其作者声明作废**（"§0–§10 记录的是修复轮之前的状态，红线达标表已过期，勿单独引用"）。因此本清单的"未落地"判定取自 **§R2.x 第二轮复审 + §R2.13 待决策项**，而非首轮总表。

---

## 1. 0911 四层修复的未落地项

### 1.A 运行模型层（A 层）

| 项 | 说明 | 状态出处 |
|---|---|---|
| **A-P0-1 三处绕过** | `_list_archive_dirs` 统一入口未消灭全部 `iterdir()` 自排序 | R2.1 记为 ✅ 已修（三个 `iterdir()` 全消）；若需确认请复跑 `scripts/verify_same_day_idempotency.py` |
| **A-P0-5** | Node 2 三处派生计数器补 `tracking_date < today` 过滤 | ✅ **已落地（排期批 3.3，2026-09-28 复核）**——三个派生计数器（dwell/exit_pressure/wave）的 `prev_*` 均来自 `_load_all_sector_trends`（`sector_analysis.py:3934`）与 `_compute_wave_progress`（`:4340`），均已带 `tracking_date < today`；波函数 docstring（`:101`）亦明记 prev_record `< today`。首轮「部分」已补齐 |
| **A-P0-6** | `ambush_position_snapshots` 改自然键 upsert + 收窄静默 `except` | 首轮解包 bug（P0-1）已修；DB 实测该表仍 **0 行**（见下条） |
| **A-P0-9** | 归档侧快照标签 `snapshot_time` / `bar_complete`，只落 `meta.json` | 首轮 ⚠️（伴随 P1-6）；P1-6 已在 R2.1 修，是否收口待确认 |
| **P4 快照路径解析** | `:1933` 仍用 `_extract_sector_from_reasoning` 解析候选 reasoning ⇒ 恒 `""` ⇒ `continue`；**DB 实测 `ambush_position_snapshots` 0 行** | R2.7(A) §8-4 记为"已修"（改 `scoring.sector_name`），副产物 `_extract_sector_from_reasoning` 成死代码。**0 行 ≠ 修复失效，见下注** |
| **OPEN-1…4** | 见 §3 | — |
| **候选池快照自上线即废数据（F-1，2026-10-11 审查发现）** | `_save_candidate_pool_snapshot._row()`（原 `:3518-3529`）按对象属性口径 `getattr(s,"code","")` 取值，但生产 universe 来自 `_extract_got_universe`（`stock_screener.py:1005`，返回 `List[Dict]`，板块键为 `sector`）⇒ dict 恒空；五份归档实测全空：20261009(1行)/20261010(1)/20261012(53)/20261013(1)/20261014(24)（20261012 当日修订行记 61 行，现盘 53 行系同日重跑覆盖，两读数都真），真实 finalists 也恒标 `is_finalist=false`。单测 `test_family_topping_suppression.py:713` 传对象不传 dict ⇒ 测试恒绿掩盖生产 mismatch。**✅ 已修复（2026-10-14，修法口径 §7 #13 已拍板「dict 直修·窄契约」）**：`_row()` 改 dict 键 `s.get(...)`（板块键 `sector`）、finalist_codes 保持 getattr、不设对象兜底；单测改传生产双形态并加非 finalist 行断言，56 passed + failing-before/passing-after 闭环。**快照零消费方**（`fxg_pair_report.py` 不 load candidate_pool.json），五份废档为不可再生的历史废证据，不改历史文件 | ✅ **已实施（2026-10-14；裁决与实施记录见 §7 #13）** |
| **埋伏道 G-A2 位置安全带 K 线接线（2026-10-13 发现）** | `_build_sector_kline_lookup`（`stock_screener.py:1901`）只从 `sector_context.ambush[].klines` 建缓存，但 `SectorDetail`（`schemas.py:267+`）**无 `klines` 字段**且 `archive.py` 全量 `model_dump` ⇒ 归档 `sector.json` ambush 条目永不带 K 线、生产 `_load_got_context` 消费的正是这些归档 JSON ⇒ 查找函数恒返回 `None` → **G-A2 位置安全带（`close ≤ high20×1.03 且 ≥ MA20×0.92`）在生产永久 soft-pass，`g_a2_position_unsafe` 永不可能非零**。候选修法：① lookup 内按条目 `code`（TDX 板块码，如 880325）实时拉板块 K 线（mootdx/TDX_REGISTRY 已有通道）；② `SectorDetail` 加 `klines` 字段（改 Node 2 产出，归档体积增大）。2026-10-13 埋伏道重放时该分支不可验（重放局限②），接线前 G-A2 实为双因子闸门（催化剂 + 置信度） | **✅ 已实施·修法③**（2026-10-14：Node 2 `_compute_position_scalars` 预计算 close/high20/ma20 三标量注入 indicators（round 4 位，短史 <20 根/ma20 NaN/零值 → 空 dict 保 soft-pass），选股侧 `_build_sector_kline_lookup` 改读 `pos_close/pos_high20/pos_ma20` 重建缓存（high20 取 **high 列**口径与 PLAN_v2 §166 重放校准一致，J1-J4 结论直接迁移；high 缺失/非正回退 close）——schema 零改动、归档体积零增长、选股路径零新增 I/O；candidates ①实时拉 ②SectorDetail 加 klines 字段弃用。首日归档（下一实跑）前生产仍 soft-pass，接线生效以新归档 ambush 条目 indicators 含三键为准；详 [`verification.md`](verification.md) 2026-10-14 补登节） |

> 📌 **`ambush_position_snapshots` 0 行的复核结论（2026-09-14）**
>
> 该表 0 行曾被与 P4「已修」并列，读起来像修复未验证。实测**不是**：
>
> | 环节 | 实测（20260914） |
> |---|---|
> | 写路径可达性 | ✅ `buy_allocations` 非空——当日有 2 笔买入（`002040` 1200 股 / `000070` 700 股） |
> | 板块名判据 | ✅ `unified_scoring[].sector_name` 有值（P2-4 生效），仅 `688127` 为 `null` |
> | 交集判定 | ❌ 埋伏池 = `{先进封装, 光刻机}`；买入的 `002040`(港口) / `000070`(CPO概念) 均不在其中 ⇒ `continue` |
>
> **唯一命中的 `002106`(先进封装) 当日未被买入。** 故 0 行是**正确行为**：路径可达、判据正确，只是从未被触发。
> 与 P2-3（`buy_budget` 截断，OPEN-D9）叠加后，这张表的空置可能长期持续——它是**下游症状**，不是 P4 的证据缺口。
>
> 代码位置已漂移：文档记的 `:1933` 现为 `portfolio_decision.py:2016`。

### 1.B 概念一致性层（B 层）

| 项 | 说明 | 状态出处 |
|---|---|---|
| **R-B4 症状恶化** | `航运概念` 从"误归军工"变成掉进**「其他」**，`光刻机` 同落「其他」——因受控词表里**不存在「设备」族**，文档自身期望不可实现 | R2.1 记为已修（实测 `_build_frame_group('航运概念') == '周期资源'`）；`光刻机` 在 R2.9 #6 记为已修（→ AI硬件） |
| **B6 量纲自述** | prompt 自述单位（`东财关注指数{/1000:.1f}`、`NGA提及{}`） | R2.1 未单列，R-B7 首轮记为 ✗ |
| **B7 / OPEN-B1** | 双 LLM 入口（删 / 保留 / 限权）→ 文档建议**保留**现状双重护栏；**未决** | `archive/got_layer_b_plan_0911.md` §7.2 |
| **OPEN-B2 / B3** | 波动率调整接线、单笔风险预算接线 → 文档均建议**不接**，仅标注未接线 | 同上 |
| **OPEN-B4** | `关注指数 ×1000` 的来历 → **git 考古已落定（2026-09-28，拍板③授权即判）**：commit `8ad119b`（2026-09-12「GOT 四层审核修复 A/B/C/D」）把原先硬编码 `*1000` 提取为常量 `EM_ATTENTION_SCALE` 并首标 OPEN-B4 TODO「后续改为存原值」。来历=东财千股千评「关注指数」原值约 0~100，为塞进 int 型 `mention_count` 字段保精度而 ×1000；展示侧 `_format_mention_display` 已按 `mention_source` 分支 /1000 还原（雪球走 `total_attention` 原值不缩）。**判定：保留 ×1000**（翻案收益仅“整洁”，代价=历史归档 `mention_count` 口径全量重标 + 碰 R-B8 不变组；展示已正确还原、无实际读数错）。`archive/got_layer_b_plan_0911.md` §7.2 |
| **OPEN-B6 / B7** | `航空` 家族归属（现落军工，标注属民航）；`保险` 是否独立成族 → 均建议本轮不动 | 同上 |
| **`sector_role_map` fallback** | `portfolio_decision.py:2858` 的 `.get(..., "mainline")` **放大风险**而非保守侧 | R2.13 #1（**需裁决**，见 §7） |
| **`archive.py` 双实现并存** | `list_archive_dirs` 与 `persistence._list_archive_dirs` 功能重叠，`_SKIP_DIR_SUFFIXES` 定义两份 | R2.9 #5 记为已修（persistence 为唯一权威实现，archive 改重导出） |

### 1.C 影子验收层（C 层）

| 项 | 说明 | 状态 |
|---|---|---|
| **C-P6** | M1 数据源改 glue 侧（`strengths[].news_read ∉ {low, unknown}`），规则侧并列对照列 | ✅ **已落地（2026-09-14）**——`scripts/verify_glue_metrics.py` 主口径已切换，规则侧降为对照列；⚠️ **只解除死锁，不解除 M1 不可达**（34.4% 仍 < 60%，两者是独立问题） |
| **C-P7** | M6 改为「其他」回收率（「无归属」计为未回收；覆盖率降为观察项） | ✅ **已落地（2026-09-14）**——同上；⚠️ 回收率（分母 = 原「其他」11 个）**≠** M6′ 覆盖率（分母 = 全部 32 候选），不是同一个量 |
| **C-P8** | 明确 M4 系数 = Spearman，增注"M4-a 的独立性以 B1 修复为条件"，M4-a 红线数值标记「待标定」 | ✅ **已落地（2026-09-26，纯注记零行为变更）**——`scripts/verify_glue_metrics.py` docstring 增「C-P8 红线口径声明」三项（判定系数=Spearman / M4-a 独立性以 B1 修复为条件且 B1 现状仍未修 / 0.6 标待标定归 C-P13），`archive/got_layer_c_plan_0911.md` §6.1 与 [`verification.md`](verification.md) §3 同步；**不改任何计算与 PASS/FAIL 逻辑**，R-C3 十锚点复验逐字节一致 |
| **C-P9** | `GlueStrength` 新增 `basis` 字段 + prompt 写明替代综合评分 | ✅ **两半均已落地**（2026-09-14 复核）——字段见 `schemas.py:1086-1089`（`default="composite"`，commit `8ad119b`，09-12）；prompt 见 `aggregator.py:824`「**此字段替代的是综合评分（技术面+资金面+消息面+情绪面）**，不是只替代技术面」。原记「无生产者」字面成立但**会误导**：`basis` 是恒真的口径声明，语义在 prompt 里，**不需要赋值语句**；归档侧 0911 起可见 `basis="composite"` |
| **C-P11** | 回填跑批（`--got-replay 20260901`…`20260910`），影子样本 0→**8 天** | ✅ **已执行（2026-09-26）**——开 `AGENT_SEMANTIC_GLUE_IN_REPLAY=true` 逐日回放 0901/0902/0903/0904/0907/0908/0909/0910（共 8 日，每日 1 次 glue LLM 调用），产物落 `{date}/_replay/agent_glue.json`（不污染生产归档）；8 份均 `status=ok`、**md5 两两互异**（非占位态）；`verify_glue_metrics.py` R-C6 有效样本由 **0 天→ 8 天**（旧 §4.1 占位态覆辙已避） |
| **C-P12** | prompt A/B（保守版 vs 全量归属版），输出 M2×M3 对照曲线 | ✅ **已实施（2026-09-26，D-C6 裁决执行）**——两版文案经负责人拍板后各跑 9 天 `--got-replay`：A 保守版（现行 prompt + 「省略不是错误」澄清句）vs B 全量归属版（任务1 禁 unknown + 任务3 全量归属低置信保留 + 禁止编造护栏）；**双保险隔离**：`GLUE_PROMPT_VARIANT=a|b`（文案，仅 replay 生效）+ `GLUE_REPLAY_VARIANT=variant_a|b`（目录）+ `prompt_variant` 留痕 + `--compare` 目录尾缀一致性校验。产物落 `{date}/_replay/variant_a|b/agent_glue.json`（0901/02/03/04/07/08/09/10/14 共 9 日，均 `status=ok`、md5 互异）；`verify_glue_metrics.py --compare` 出 **M2×M3 对照矩阵**（A 均值 M2=35.5%/低置信 6.8%，B 均值 M2=46.3%/低置信 40.8%，印证 §2.6 拉锯；矩阵见 `cp12_prompt_variants_draft_20260926.md` + 预审表 `cp12_m3_audit_20260926.md`）。⚠️ **0902 披露**：B 版输出撞 max_tokens=16000 截断，临时用 24000(A)/32000(B) 重跑，该日与其他日(16000)不对称、破坏单日对照同参，标定读数须剔除/标注。R-C6 **对照矩阵完整**（两版各 9 天 ≥8，达标判读归负责人）；新增 `tests/test_glue_prompt_variant.py`；R-C3 锚点复验不变（prompt 变量不进规则侧口径）。解锁 C-P13 标定 + OPEN-C1 阈值重标的样本输入 |
| **C-P13** | 红线标定 | ✅ **已拍板 C-P13a（2026-09-26）：等 C-P12 A/B 样本齐后一并标定**——**样本已齐**（C-P12 两版各 9 天 M2×M3 对照矩阵已产出，见 `cp12_prompt_variants_draft_20260926.md`，含 0902 max_tokens 不对称披露）；标定数值仍归项目负责人，脚本不代判（注：有效对照日 8 天，0902 建议剔除）。**【事件级复核（2026-09-27）】**：`cp12_event_level_ab_20260926.md` 揭示两项新质量发现——⚠️ **0902 A 版为退化重复循环（191 条垃圾，应整日作废而非降权）**、⚠️ **B 版存在真·过度归属幻觉（0903 房贷→24 板含减肥药/短剧游戏）**，现有 10 行分层预审样本抽不到高扇出病态事件、会低估 M3_B；**架构结论**：A/B 是同一生成架构在召回/精确单旋钮上的两端，拉锯无解，应转向「接地式召回-验证」管线（设计笔记见 `cp13_grounding_pipeline_research_20260926.md`，红线 0.6 应标在校准后的置信度而非自报 confidence） |
| **C-P3** | `replay_mode` 下允许 glue（受新开关控制，默认 `false`） | 首轮 ⚠️（replay 分支新增落盘副作用，违约） |
| **`0903.md` §8.1 口径** | M1′/M6′ 行的字段路径与数值三重错误（路径不存在 / 数值是规则侧的 / 正确值未采用） | R2.4；R2.7(A) P1-8 记为"部分修"（三子项均未按 C 层定义落地） |

### 1.D 0902 对账层（D 层）

修复清单 D-P1…D-P14 中**未落地或部分落地**：

| 项 | 说明 | 状态 |
|---|---|---|
| **D-P1** | `divergent` 阈值与分位可观测（样本数 / 5% 分位 / `min()` 后最终阈值 / 每确认板块落盘） | ✅ **改判：随 A6 阶段 2 退役消解（排期批 3.2，2026-09-28 实测）**——原目标 `_divergent_threshold`/`_cross_check_capital` 已删（§4.2 动作 1），现 `divergent` 纯由 glue `capital_read=low` 经 `_GLUE_CAPITAL_READ_MAP`（`aggregator.py:1520-1523`）分类映射产出，**无阈值/分位可观测**；为其加分位落盘会制造新死代码（§9 缺陷谱系），故不改代码、只账本改判。历史基线（§8 #8 divergent_trigger_days=6）口径已换为 glue 时代 |
| **D-P2** | 埋伏闸门逐层漏斗 `ambush_gate_funnel`（含 `evaluated` / `skipped_reason`） | ✅ **已落地（2026-09-26）**——`aggregator.py:2386-2397` gate_funnel 各闸补 `skipped`/`skipped_reason` + `_gate_stat` 计数唯一入口；死闸（`hot_sectors` 空 ⇒ G2/G3）与资金流缺失（`accum_strength=="missing"` ⇒ G4）改记 `skipped` + reason，不再虚计 `evaluated`；**不改 `_run_ambush_gates` 判定逻辑**；单测 `tests/test_node6_ambush_funnel.py`（空 hot_sectors→skipped、决策路径快照不变、同日重跑逐字节幂等） |
| **D-P3** | 定义并落盘「正式池水位」目标 `AMBUSH_POOL_TARGET_RANGE` | ✅ **已收口（2026-09-28 复核实测）**——双源已消解：常量单源 `catalyst_config.py:159`，`archive.py:454` 已改 import 读取（不再硬编码 `(2,6)`）；原记「常量双源 + 过期 TODO」作废，TODO 注释已同日更正。取值本身仍归 OPEN-D7（暂定 `(2,6)`） |
| **D-P5** | 闸门文档诚实化（「4 层闸门」→ 标注 G2 注意力闸 / G3 未启用 + 加「未评估」留痕） | ✅ **已承接（2026-09-26）**——`architecture.md:506-509` 已标注 G2 注意力子闸 / G3「结构性不可达」（09-26 更新）；剩余「未评估」留痕由 D-P2 的 `skipped_reason` 承接（真正的载体在 `architecture.md`，非 `CLAUDE.md`），无单独动作 |
| **D-P9** | `scripts/check_audit_claims.py` | 已建并入版本控制；实跑 `unverified = 9`（**2026-09-26 收口复算：`unverified = 7`**，差异均可归因，见 §2 注） |
| **D-P10** | 附录 A 的可复算性（与 R-D2 对齐） | ✗——实算 4 项中 2 项与文档不一致 |
| **D-P11** | E3 第三层：修解析 + 落盘分支走向 | 首轮"仅解析层"（P1-4），R2.1 记为已修（改由 `sector_role` 决定） |
| **D-P12** | E3 第一层：口径声明 + 落盘绑定次数（**不归一化**） | 部分——✅ **绑定次数已落盘（2026-09-26）**：`portfolio_decision.py:219-241` 从已生成 `allocation` 反推 `buy_allocation_count` + `binding_count`（命中显式 limit 的买入次数，不归一化）并入 `sector_exposure_binding`，schemas 描述同步；**仅可观测留痕、不参与决策**（接线 = 拍板项，未做）。**仍残留**：`PortfolioDecision.sector_exposure_binding` 无下游消费者 |
| **D-P13** | E3 第二层：改读 `sector_role` | 首轮 ✗（只有 `sector_role = None` + `pass` + TODO），R2.1 记为已修（改读 `sector_role_map`） |
| **D-P14** | E10 删死参数 + 修注释 | R2.1 记为 ✅ |
| **`_temp_check.bin`** | 仓库根游离调试残片 | R2.1 记为已删（本次核验：确不存在） |

### 1.E 全修轮之后仍残留的项（来自 §R2.x）

| 项 | 位置 | 说明 |
|---|---|---|
| 注释与实现不符 | `portfolio_decision.py:2837-2838` | ✅ **已自愈**（2026-09-26 核验）：代码位置已漂移至 `src/got/nodes/portfolio_decision.py:3819-3821`，注释已如实写明「未命中映射时 fallback 为 `"mainline"`，反推逻辑已在 D-P13 移除，`sector_exposure_limits` 仅作参考值落盘」——原「注释虚构反推逻辑」的不符状态解除。**仅剩 fallback 取 `"mainline"` 的策略裁决，归 §7 #1，本项不再单独跟踪** |
| `sector_limit_detail` 落无用字段 | `portfolio_decision.py:2876-2878` | 仍落 `role_threshold` / `stock_limit`，但分支已不由它们决定 |
| `sector_role_map` fallback | `portfolio_decision.py:2858` | 与 §1.B 同项——放大风险，**需裁决** |

### 1.F 验收工器的能力缺口（2026-09-14 实测新增）

两项**工具/接线缺口**，它们是「红线跑不出结果」的直接原因。**与代码 bug 无关**——是验收工器本身不具备产出输入的能力。

| 项 | 位置 | 说明 |
|---|---|---|
| **`--got-replay` 只跑 Node 6** | `main.py:1318-1365` | 注释自述「只跑 Node 6，从归档加载数据，不跑 Node 1-5，**不写归档**」，仅产出 `_replay/unified.json`。⇒ ① `portfolio.*` 字段缺失（R-B8 需要的 Phase 2 未跑）；② `sector.json` 缺失（Node 2 未跑）。**更根本的是②**：B 层修的是 `family_keywords.py` + `sector_analysis.py`（**Node 2** 词表），而该回放**验不到 Node 2** ⇒ `got_layer_b_plan_0911.md` §6.3 写的「跑 Node 6 + Phase 2」与 B 层实际改动位置对不上。R-B8 / R-B9 / R-C7 均受此阻塞。**【2026-09-26 注】文档层已诚实化（`architecture.md`/B 层计划已标注回放只验 Node 6）；是否扩链路（Node 2 依赖当日外部行情、历史不可复现）归 §7 裁决 #6**。**【2026-10-14 注、本项已结】**§7 #6a 已裁不扩链路：R-B3 / R-B8 / R-B9 依 #6a 结案（工器设不覆 Node 2 属设计边界，非回归），R-C7 由 `TestC3ShadowPeriodEquivalence` 行为面单测替代结案。取证落笔见 [`verification.md`](verification.md) §4/§5/§5.2.1/§5.3 修订。本行保留作为“为何不扩”的设计边界记录 |
| **Phase 2 路径不落 T1 归档** | `stock_screener.py:958` vs `:2784` | ✅ **已自愈（2026-09-26 实测收口）**——T1 verdict 自 09-15 起由 `_save_shadow_records()`（`portfolio_decision.py:3063`）落 `shadow_t1.json`，实测 6 个归档日（0915/0916/0917/0921/0922/0924）有产物。原文描述仍成立：`_save_got_result()` 只在 `run_got_mode()` 内被调用，`data/got_screener/` 停更的是**选股回测快照**（另一产物，Standalone 模式仍产出），非 T1 verdict——两者语义不同，不属同一缺口 |

> 📌 第 2 项对 A5 影子期的连带影响见 [`verification.md`](verification.md) §1.2。

### 1.G v3.5 波次化计划的未落地尾巴（2026-10-10 核实状态头时发现）

【计划】[`plans/ambush_split_plan.md`](plans/ambush_split_plan.md) 内嵌的 v3.5 节原挂「设计收口，待实施」，与同文件文首「主体已实施」矛盾——**两边都不对**：S2–S5 核心已在线（`decide_wave_days` / `_wave_coeff` / `MainlineEndurance` 全链路 / `calibrate_wave_coeff.py` 均在库），但其中**两项子设计当时从未落地**（已逐条 grep 实测，不是标注过期）——**【2026-10-12 收口：两项均已结，① 已实施、② 负责人裁决作废】**，下表保留原判定供追溯：〔2026-11-18 追记：`_wave_coeff` + `WAVE_LIFECYCLE_COEFF` 已确认全仓无调用点、`calibrate_wave_coeff.py` 随之删除，见 CHANGELOG 同日条〕

| 项 | 出处 | 事实 | 处置 |
|---|---|---|---|
| 存量 NUL 幽灵行清理 | 该计划 §3.1 第 1 条 | ~~`scripts/cleanup_nul_sector_names.py` 不存在；只做成了写入侧 `strip('\x00')`…存量 95 行/48 组合~~ | ✅ **已实施（2026-10-10 本批，commit `70e4748`）**：95 脏行全清——46 组合删脏行（有干净孪生）、2 组合改名保留（`880856 定增股`/`880823 微盘股`，`REPLACE(char(0),'')`），复查 0 脏行；库备份 `data/stock_analysis.db.bak_nul_20261010`。写入侧 `strip('\x00')` 保持不变（防复发） |
| `wave_days` 历史回填 | 该计划 §3.2 第 3 条 | `scripts/backfill_wave_days.py` **不存在**；代码注释曾把它写成既有实现（死引用），10-10 已订正为口径约束 | **✅ 已裁决作废（2026-10-12 负责人：「不做，按作废处理」）**：波次口径自 09-01 起在线累积，旧逻辑产物回填值本就不得进校准样本（该计划结论 A），回填无使用方 ⇒ **从待实施面正式移出、不再排期**；该计划 §3.2 第 3 条与 v3.5 状态头已同步作废注记 |

> 同节另两项非缺口：§3.5 校准首跑只等埋点满 **40 交易日**（当前 `data/wave_calibration.jsonl` 实测 1331 行 / 22 日，2026-09-01…2026-10-09）⇒ 属 [`verification.md`](verification.md) 那类「只等时间窗」；§1.4 搁置的报告建议 2/3/4/5 仍是明示搁置，不在此挂号。
>
> ⚠️ **测 NUL 的方法陷阱（上一轮差点拿假读数写账）**：SQLite 里 `WHERE col LIKE '%' || x'00' || '%'` **不是**「含零字节」判据——Blob 参与拼接后模式等价于 `'%'`，实测把 `node2_sector_trends` 全表 9459 行、乃至根与脏行无关的 `news_intel.name`（212/212）**全部报成命中**；上表的 95 行是改用 **Python 侧逐行 `"\x00" in value`** 复算的结果。另因绑参含 NUL 会被 sqlite3 直接拒（"the query contains a null character"），此类扫描只能取回值后在宿主语言判。

### 1.H 入场分道收尾项（2026-10-10，工流 A 已结案；B 的三条处置按负责人裁决已定）

背景：负责人已裁「**工作流 A 已完成**」——冻结机制实测生效（日志：1006「冻结放行 6/7」、1009 09:11「9/16」；归档：「蓄水池=15 **含数据缺失0**」），原验收项 `final_pool > 0` 属划界错误，**不再卡 A**，【入场分道总计划】状态头已同步。

| 项 | 处置 | 事实与出处 |
|---|---|---|
| **埋伏候选的事件→板块映射覆盖盲区** | ✅ **已拍板（2026-10-15 负责人：修法②+②b 两开关全翻 true，开始影子读数）→ 真·待读数**：`GOT_MACRO_FANOUT_ENABLED` 与 `GOT_MACRO_SECTOR_ALIGN_ENABLED` 缺省 "false"→"true"（`catalyst_config.py:180,185`），当日生效。**与 glue 的分工口径（负责人已确认）**：glue L3 `_supplement_from_relations`（aggregator.py:3301）管 LLM 语义连接且已在用（`GOT_AMBUSH_RELATIONS_WIRING` 缺省 on）；修法② 修的是 L0 词表出生正确——`macro_rule` 事件 `affected_sectors` 旧值「周期/消费」为伪类目、从不命中 concept_set，改真实板块名+扇出解析 `resolve_macro_fanout_sectors`（catalyst_calendar.py:41-64，normalize→concept_set 过滤→门控）。**互补不重复**：glue relations 宇宙偏科技/半导体（1009 全部 relations 仅 7 板块 15 条）救不全周期/资源/消费名单（1015 实测 relations_supplement legacy_miss=7 / 命中 0 / 补挂 0）。**实测增益（10-15 模拟）**：PMI 扇出 1→5 板块、CPI 0→6 板块，社融/LPR 两态无差——增益集中在 PMI（月末）/CPI（月中 9-12 日）事件日。**转正判据**（已登 [`verification.md`](verification.md) 2026-10-15 节）：题材类零事件率 <30%（基线 ~100%）+ still_missed 降 ≥50%，连续 ≥10 交易日 | **真·待读数（2026-10-15）** | 详 [`plans/埋伏池归零下游拦点分析_20261010.md`](plans/%E5%9F%8B%E4%BC%8F%E6%B1%A0%E5%BD%92%E9%9B%B6%E4%B8%8B%E6%B8%B8%E6%8B%A6%E7%82%B9%E5%88%86%E6%9E%90_20261010.md)。要点：1009 实测 16 个候选中 **11 个整链零事件**（生产口径 `relations_supplement`：14 落空里 10 个连 glue relations 也没命中），而**不是 0.7 门槛拦的**（全库 50 事件 43 条 ≥0.7；`macro_rule` 恒 1.0、`global_map` 恒 0.8 属硬编码恒过；全天仅钠电池 1 例被拦）。根因是**两个板块宇宙不相交**：映射表 13 条/33 板块与名单精确交集 2 个、narrative 34 板块交集 1 个、`macro_rule` 10 条的 `affected_sectors` **全为空** |
| **工作流 B 的拦单留痕未落盘（兼命中计数）** | ✅ **已实施（2026-10-14，修法② tombstone + 基线子块收口）** | 原 0 留痕已写（`_score_candidates` 逐单留痕 → `self._bear_gate_shadow` → `_save_shadow_records()` 第 5 项落 `data/got_daily/{date}/shadow_bear_gate.json`，判据已登 [`verification.md`](verification.md)「bear gate 拦单留痕产物」节），**10-12 全流程实跑曾把它推翻**：日志 10:02:11「Node1=bear 收手闸门**命中 1 单**（dip_mode=veto）」、10:06:10 第二轮「命中 0 单」，而 `shadow_bear_gate.json` **未落盘**（当时归因「每轮重置互相覆盖」，记修法①跨轮累积 + 修法②无命中也写 dict）。**2026-10-14 复核订正**：1012 当日 09:49 run 为**单次** `_score_candidates` 调用——10:02 命中出自 **FXG veto 双跑的基线实例**（独立 `PortfolioDecisionNode`，不走 `run()/_save_shadow_records`，永不落盘），10:06 真实轮 0 命中 ⇒ 无产物；「每实例内多轮重置互相覆盖」在生产拓扑（每实例单次调用）下不存在，**修法①作废**。真实盲区两条，修法②双改收口：**改动 A（tombstone）**：`portfolio_decision.py` 组装块删 `if _bear_gate_hits:` 门，每轮无条件组装 dict——0 命中写 `{"executed": false, "hits": 0, "flagged_stocks": []}`（`executed`=闸门条件激活与否，非旧恒 True；新增 `node1_regime` 记触发口径 Node1 raw，`regime` 保留 Node6 unified 展示口径——1014 实况两者并存属正常）；`_save_shadow_records` 早退判据与 bear_gate 落盘行改「dict 必落、未组装（list）不落」⇒ 0 命中日 tombstone 覆盖 stale 旧文件，缺文件三义混写（无拦单/基线轮未落盘/重跑覆盖）消除。**同日重跑语义=last-writer-wins（有意设计，与归档覆盖惯例一致）**：末轮 tombstone 覆盖前轮命中属「早轮被取代」而非「丢失」——生产拓扑每实例单次调用，同日多真实轮仅人为重跑时出现，末轮即当日终态。**改动 B（基线子块）**：`orchestrator._maybe_capture_fxg_baseline` 产 `fxg_baseline_scoring.json` 时增 `bear_gate` 子块（`dict(_bg) if isinstance(_bg, dict) else None`），基线实例拦单观测随既有产物留痕、不开新文件。测试：`test_bear_entry_gate.py` +5 例、`test_fxg_veto_baseline_pair.py` 集成冒烟补端到端断言；conda 与 .venv 双 101 passed（四套）。判据随 [`verification.md`](verification.md) 2026-10-14 段重定：**缺文件＝当日未跑 Phase 2；文件在＝跑过就有产物（0 命中读 `hits:0`，命中读 `flagged_stocks`）**。红线「纯观测不改 action/buy_budget」仍守——闸门行为本身（`GOT_BEAR_ENTRY_GATE` 缺省 on）未被触碰 |
| **非 bear 环境主线/埋伏两路合并排序待分析** | **待分析（2026-10-13 负责人裁定缓析，零代码）** | 负责人原话：「现在拆成两路在 bear 的环境下只去埋伏没问题，非 bear 环境**怎么排序**还需要分析」。现状：ENABLED 时 D4 汇总层主线优先、lane 票仅补空位不挤主线；合并层无 ACTIVE 门控维持现状。需要产出：非 bear 日（transition/bull）两路合并层的排序规则设计与胜率验证设计（可消费 `bear_gate_watch` 供给面样本与 Step 0 J1-J4 基线）。当前 `bear_gate_watch` 口径=未豁免 ambush 型票（含未过闸票），为排序分析攒样本。**2026-10-14 裁决（[裁决分析稿](plans/GOT三问架构裁决_20261014.md) §3）：非 bear 合并排序规则 = regime×lane 预算路由（显式分道预算分配，不做单尺重排）；分道预算 f() 须绑前向超额校准源后落码（实施挂实施计划 Phase D（[实施计划](plans/GOT三问架构裁决_实施计划_20261015.md)），win_rate 收口判据 n≈78，±10pp @ p=0.28 正态近似，待负责人定标）**。 |

> **B 的验收状态拆成三块**（2026-10-10 负责人逐条定性；**2026-10-14 修法②+基线子块落地后本表回到一条真·待实施：第一 row 的 A-2 盲区（开关仍缺省关）；① 已收口**）：
> ① ~~**拦单留痕未落盘 → 待实施**~~ → ~~✅ 已实施（2026-10-10，commit `70e4748`）~~ → ~~⚠️ 2026-10-12 实跑证伪：当日命中 1 单却零产物，重回真·待实施~~ → **✅ 已实施（2026-10-14，修法② tombstone + 基线子块收口，1014 复核订正归因为「基线实例永不落盘 + 0 命中日无 tombstone」，修法①作废；见上 row）〔误伤率样本链路已通：tombstone 补齐盲日、基线子块补齐基线侧〕**；
> ② **非 bear 日零行为变化无样本 → 不是缺陷，是条件不全**（0930/1008/1009 连续 bear，attack_power 0.150/0.1633/0.1735）⇒ 不建 WI，等自然出现一个 transition/bull 交易日再验；
> ③ **「埋伏被放行」从未真实触发 → 移出 B 的责任边界，归 A-2 线**（本表第一 row：事件映射覆盖盲区导致埋伏池为 0，没有埋伏买入可供豁免）⇒ 不再计入 B 的验收项。
>
> 另两条不在此挂号：① 「资金流数据源修复后重调 G4」已**不是 A 的卡点**（G4 已被冻结旁路），只影响“撤开关后池子会怎样”，原条目仍留在【总计划】§八.5；② C 已终结，不再是“等开关”条目（见下 §1.I）。

### 1.I 持仓模块线（2026-10-10 工作流 C 终结后的唯一归集点）

负责人裁：「**C 直接终结**，持仓模块后续要大改；以 C 作为开头另设一份持仓模块的待分析/待实施文档」。该文档（[`plans/持仓模块重构_待分析与待实施清单_20261010.md`](plans/%E6%8C%81%E4%BB%93%E6%A8%A1%E5%9D%97%E9%87%8D%E6%9E%84_%E5%BE%85%E5%88%86%E6%9E%90%E4%B8%8E%E5%BE%85%E5%AE%9E%E6%96%BD%E6%B8%85%E5%8D%95_20261010.md)）是持仓侧问题的**唯一归集点**，本清单只挂号其中已定性的待实施项，不重述细节：

| 项 | 处置 | 一句活 |
|---|---|---|
| **WI-P-1 移动止盈的近似 HWM 误触发** | ✅ **已实施（2026-10-10 本批，commit `70e4748`）** | `_lifecycle_sell_signal` 加 `hwm_approx: bool = False`，追踪止盈分支判据加 `and not hwm_approx` ⇒ 近似 HWM 不再触发清仓/减仓；守卫测试 `test_approx_hwm_deep_loss_noop`（含 approx=False 对照）；口径落 `UnifiedScoringResult.hwm_gain/hwm_approx/entry_source/lifecycle_phase_source` 观测字段。`GOT_TRAILING_STOP_ENABLED` 开启前置已解除（其余快照地基问题归持仓文档） |
| **WI-P-2/3 持仓观测补字段**（`hwm_gain`/`approx`/`entry_source`；`lifecycle_phase_source`） | ✅ **已实施（2026-10-10 本批，commit `70e4748`）** | `UnifiedScoringResult`（`src/got/schemas.py`）新增 `hwm_gain`/`hwm_approx`/`entry_source`（thesis/ambush/none）/`lifecycle_phase_source`（sector_intel/anchor/extended/None，口径较原设想微调，已注明持仓文档）；度量不再靠解析 reasoning 文本 |
| **WI-P-4 GATE-1 影子期开工** | ✅ **已实施（2026-10-11 本批）** | `.env` 置 `GOT_TRADABILITY_GATE=shadow`（dotenv 回读验证）；`.env.example` 开关区登记三态+降级红线；判据节落 `docs/got/verification.md`「GATE-1 tradability 影子留痕」（转正门槛：≥10 交易日 + `quote_unavailable`<10% + 无误拦截实证，数值归负责人）。`tests/test_gate1_tradability_wiring.py` 26 用例全过 + shadow smoke 通过。零生产代码改动。剩余：下一交易日生产归档确认 `tradability_shadow.mode=="shadow"`（无卖单日 null 属正常） |
| **WI-P-5 W3 多账户/外币口径** | **挂起→归持仓文档** | 原登在 §3.1 OPEN-1（W3/W4 单独立项）；它同时是 `GOT_SELL_SOURCE_ENABLED` 转正硬前置，**不靠攒天数解决**。**【10-12 再归集】已并入持仓文档 WI-P-7（四条 shadow 去留）的 ① 一并处理**。**【10-15 B1-b】GOT 消费侧聚合已落地**（`_all_positions` 合并视图，见 §3.1 OPEN-1 修订段）；PortfolioService 真相源未动（裁决稿 O4），**外币折算口径仍开放** |
| **持仓侧四条 shadow 去留（WI-P-7）** | 🔒 **已冻结（2026-10-12 A1 #4 裁决）** | `sell_source_shadow` / `exposure_enforce_shadow` / `signal_size_shadow` / `mature_reduce_shadow` 四线**不再积算转正天数**（它们全部依赖持仓侧输入：W3 口径 / conf_w 未校准 / 空仓日无买入分配 / T-2 生命期标签断供），去留归持仓大改逐条判「留/改/删」；裁决前不得开对应 enabled 开关。已产读数保留在案但不作转正依据。详 [`plans/持仓模块重构_待分析与待实施清单_20261010.md`](plans/%E6%8C%81%E4%BB%93%E6%A8%A1%E5%9D%97%E9%87%8D%E6%9E%84_%E5%BE%85%E5%88%86%E6%9E%90%E4%B8%8E%E5%BE%85%E5%AE%9E%E6%96%BD%E6%B8%85%E5%8D%95_20261010.md) WI-P-7 与 [`verification.md`](verification.md) 影子五线表 |
| **WI-P-6 `mature_reduce_shadow` 三态定稿** | ✅ **已实施（2026-10-12，A1 #3）** | 字段由裸 list 改为自描述 dict `{hits, holdings_seen, skipped_reason}`，以区分「未跑 / 无持仓 / 真有持仓但无到期标的」（原 `[]` 三义混写→10-09/10-10 读数无法归因，与同日 antibias 零产物同谱系）。纯观测零决策改动，无下游消费者（仅 schemas + 落盘），故可就地改形；新增 `tests/test_mature_reduce_shadow_probe.py`（5 例）。**接线已完成：该字段的语义与「持仓大改时必须返工」的钩子已写进持仓文档 §三 WI-P-6 与新增的 §六「大改返工钩子」表，verification.md 影子五线表同步定稿** |
| **决策编排层 v0（三问裁决 Q3 落地）** | ⏳ **待实施（2026-10-15 挂号，挂 Phase C）** | [裁决分析稿](plans/GOT三问架构裁决_20261014.md) §5/§7：持仓模块「大改」的正确形态 = 新建决策编排层（`src/got/decision_plan.py`：trade_plans plan 级对账 + `--got` 通知接线 + thesis 状态机 + lane 观测量影子），**零新增 LLM**；`portfolio_service` 账本职责维持（裁决稿 O4：不塞决策逻辑）。**thesis 生命周期状态机定稿是 Phase C4 前置，挂 step 0 裁决门（Phase B，用户裁决）**。详持仓文档 §七（交叉引用节，同日新增）与[实施计划](plans/GOT三问架构裁决_实施计划_20261015.md) Phase C |
| **决策层 agent 化（§7 step 5）** | 📋 **挂号不实施（2026-10-15，本计划明确排除）** | [裁决分析稿](plans/GOT三问架构裁决_20261014.md) §5：决策编排层 v0 全确定性代码；agent 化（风险团 veto 等真实执行语义的 LLM 化）是 v0 稳定后的后置升级，「成熟后另立项」，本轮零实施、零接线。与 T1 Agent 终审同一范式：先影子验证准确率再谈写权限 |

> 持仓侧现状（10-10 实测）：`portfolio_decision.json` 已有 6 个 `*_shadow` 字段在产，而 `.env` 对持仓/卖出侧开关**一个都没设** ⇒ 全部 shadow/off。买入侧三闸门在爬坡、卖出侧零转正，这个不对称就是持仓大改的起点（详见该文档 §一）。

---

### 1.J 数据流断路（2026-10-11 审查新发现）

按 CLAUDE.md「节点 Schema 数据流」表逐链路「生产→Schema→持久化→决策消费」四段验证。四条均为**新发现**，与既有在册三条（P1-4 `associated_sectors` / OPEN-C3 ② range_reversal 系 / D-P12 `sector_exposure_binding`）不重叠、不重述；grep 证据口径与三态判定详见 [`reports/got_audit_20261011.md`](../../reports/got_audit_20261011.md) §3b 矩阵 #9/#11/#19/#22（报告不入库）。

| 字段 | 四段实况（2026-10-14 复核实证） | 判定 | 处置（2026-10-14 负责人分侧裁决） |
|---|---|---|---|
| `SectorContext.industry_top[]` | `node2/industry.py::_fetch_and_score_industry_boards`（2026-11-16 拆分前位于 `sector_analysis.py:745`；mootdx 881xxx 行业板块列表 + 并发 K 线 + 4 维百分位 → Top10）→ `schemas.SectorDetail(lane_hint="neutral")` → sector.json 落盘 ✅（**54 归档日零缺失**；20261014 实测 10 条、score 98–99，但 `state` 全 `neutral`、`tier` 全空；v2 起 `state` 字段本身已删除，行业行仍不产 lifecycle/tier）→ 消费仅生产者自身文案；Node 6 / Phase 2 / 选股 / archive 渲染零 grep。〔**10-14 订正**：原记「消费仅生产者自身」不全——`scripts/calibrate_optimal_stop.py:116` 的 GATE-2 扫表名单已含 `industry_top`（`tests/test_optimal_stop_priors.py:52` 亦以它造样本），但其主线判据要求 `state in {active_mainline}`，而该宇宙 state 恒 `neutral` ⇒ **名义被扫、实质零贡献**〕 | **断**（决策面零消费；字段进归档可复算，非死字段） | ⏳ **待分析实施**（负责人裁：先出分析稿再谈接线，不直接接）→ 归 §7 **#15** |
| `CapitalContext.confidence_multiplier` | `capital_analysis.py:279` 产 → schemas:483（必填、无默认）→ capital.json 落盘 ✅ → 消费仅生产者自日志（`:134`/`:604`）；Node 6 / Phase 2 零 grep。〔**10-14 复核实测：字段已退化为无中间态的二值常量**——`DIMENSION_WEIGHTS` 仅 2 维且 `EXEMPT_DIMENSIONS={northbound_realtime}` ⇒ `effective_total=1`，`min(1.0, len(available)/1)` 只能取 1.0 或 0.0；20261014 读数 `1.0` + `single_dimension=True`，而 `0.0` 只在 `not available_scores` 分支出现、那次整块已 `status=failed` 走全链降级〕 | **断**（且已不携带信息量） | ✅ **已实施（2026-10-14）**。改动面（实做与原登记对照，两处保守预警经实测证伪）：① `schemas.py:483` 删字段；② `capital_analysis.py` 七处命中（`:134`/`:261`/`:277`（注释）/`:279`+`effective_total` 计算/`:299`/`:604`/`:667`）；③ **14 个测试文件 / 17 处**传该 kwarg（全量计数口径，`tests/*.py` 逐行匹配、**非截断读取**：`test_a6_wiring`/`test_aggregator_run_smoke`/`test_ambush_nomination`/`test_ambush_pool_consumption`/`test_ambush_relations_wiring`/`test_bear_entry_gate`/`test_cross_node_signals`（2 处，**其中一处是 dict 形态 `"confidence_multiplier": 1.0`**）/`test_family_topping_suppression`/`test_mature_reduce_shadow_probe`/`test_meg_momentum_exhaustion_gate`/`test_node3_multiday`（2 处，**含 `0.0` 用例**——〔10-14 实做复核：该例断言的是 `_check_accumulation_gate` 的 `strength=="missing"`，真相源是 `status` 而非本字段 ⇒ **无需改写断言**，原预警按保守登记〕）/`test_node6_ambush_funnel`/`test_node6_glue`/`test_winrate_optimization`（2 处，**含一处属性赋值 `capital.confidence_multiplier = 1.0` :58**））；④ 文档两处：`CLAUDE.md:303` Node 3 输出表 + [`architecture.md`](architecture.md):331「缺失北向→不降低 confidence_multiplier」句；⑤ **归档兼容已核**：`schemas.py` 无任何 `model_config`/`extra` 声明 ⇒ Pydantic v2 缺省 `extra='ignore'`，历史 capital.json 多出的该键 load 时静默忽略、读侧不炸（【埋伏计划】§3.1 #5 同条款的反向应用）。**实做时发现两处超出原登记的连带改动**：⑥ `EXEMPT_DIMENSIONS` 常量一并删除（全仓仅 `:53` 定义与 `:278` 被删分母两处引用，留着即 §9 死代码谱系），其语义由 `DIMENSION_WEIGHTS` 上方注释与 `:246` 「缺失不标记 fetch_failed/missing」路径继续承载；⑦ **Node 3 LLM prompt 里一条结构性假约束顺手拆掉**——降级分支原写「置信度 {confidence_multiplier:.0%}。若置信度≤50%，请在结论中提示……」，而走到该分支时该值**恒为 100%**（sector_flow 不可用已在 `status=failed` 提前返回），「≤50%」永不触发 ⇒ 改为不带假百分比的限定措辞（**此处是 prompt 文案变更**，仅在 `missing_dimensions` 非空的日子生效，off 态逐字节不变原则不受触发：该 prompt 本来就在跑）。**回放/幂等口径（10-14 实做复核，原登记需加 SKIP 的预警不成立）**：验器**不读 capital.json**——`verify_layer_b_consistency._collect_state_fields` 按显式字段清单只取 unified/sector/portfolio 三份（文档自述「不做全文件 diff」），故无需加「按设计 SKIP」标注；R-C3 十锚点复验 `--date 20260910` **PASS 逐位一致**（`1/2 PASS | 0 FAIL | 1 SKIP`，R-C6 按设计 SKIP）。**归档兼容已实证**：全量 54 份历史 `capital.json` 逐个 `CapitalContext(**json)` 加载全部通过、`model_dump()` 不再含该键（探针 `.review_tmp/_conf_mult_probe.py`）；`run_phase2_only.py:56` 这类从归档 dict 重建的路径同受 `extra='ignore'` 保护。**保留 `single_dimension`**（同一降级事实的诚实表述，今日实测有效）。**本裁决覆盖** [`regime与数据流断路_文献对照分析_20261011.md`](plans/regime与数据流断路_文献对照分析_20261011.md)（原根目录 `GOT_问题分析_PLAN.md`，10-14 治理轮移入 plans/）分析二「接为 Step 2 乘法置信权重」的建议——接一个二值常量进 composite 只做无谓缩放 |
| `SentimentContext.sentiment_dispersion` | `sentiment_analysis.py:173→224`（`_compute_sentiment_dispersion`，千股千评「综合得分」列的 `std/\|mean\|`）→ schemas:632（default 0.0）→ sentiment.json 落盘 ✅ → 全仓消费零 grep（含 archive 渲染）。〔**10-14 复核实测**：46 个有值归档日读数全部落在 **0.087–0.104**（今日 0.093）、零值日 0 天 ⇒ 判据线 `dispersion<0.35` 从未逼近，近似常量；且 `0.0` 同时是三条无数据路径的兜底值（`em_data` 缺失 / 列名不存在 / `len<10` 或 `mean==0`），与「情绪高度一致」不可区分〕 | **断**（纯 schema 躺平） | ↪ **已改归属**（负责人裁「先合并」）→ 并入 §3.1 **OPEN-2**「情绪面信号只到展示层」同段死支路一并裁，本行不再单独挂号。合并理由：孪生输出 `contrarian_signal` 由**同一函数**（`:983` 返回体）产出，OPEN-2 在册的 `contrarian_signal`/`trading_signal` 与本字段是同一条死支路的三个出口，分开裁决会得出互相矛盾的结论 |
| `UnifiedContext.cross_node_signals[]`（整组） | `aggregator._detect_cross_node_temporal_signals` 产 → ✅ → unified.json 落盘 ✅ → 观测面三消费者（`archive.py:556-566` 渲染 + `persistence.py:794-810` `signal_count_30d` 日粒度计数 + `aggregator:4722` T3 仲裁 prompt 注入）；**决策面（Phase 2 / 选股 / 仓位公式）零 grep** | **半断**（数组级零决策消费，覆盖 OPEN-C3 ② 已登记的单信号情形；T3 prompt 属影子/观测面不计决策消费） | ⏳ **待分析实施**（负责人裁：先出分析稿再谈接线）→ 归 §7 **#16**。〔**10-14 两处事实订正（防按错口径开工）**：① 原记「产（11 类信号）」**错**——检测函数只产 **4 类**（`schemas.CrossNodeTemporalSignal` docstring 与代码 `signal_type=` 字面量均为 4 个：bull_confirmation / sentiment_top / catalyst_confirmation / range_reversal）；「11 类」属 Phase 3b `disagreement.py` 的**冲突分类**（见 §5 Phase 3b 行门槛口径），与本字段无关。② 54 归档日触发分布实测 = **`range_reversal` 18 条、其余 3 类 0 条**（今日 10-14 为 0 条）；`bull_confirmation` 的门是 `regime=="bull" and dwell≤2`，读的正是被钉死的 `unified.market_regime`（§7 #14，dwell 已 17）⇒ **本条断路与 #14 串联**：不解 #14，接了线也只有一类信号可接〕 |

**处置（2026-10-14 负责人分侧裁决，取代原「四条整体结项」口径）**：**二删除（已于 2026-10-14 实施完毕，改动面与实做复核见上行）**｜ **三先合并**（并入 §3.1 OPEN-2 一并裁）｜ **一、四改为待分析实施**（需额外分析，先出分析稿、不得直接接线，登记 §7 #15/#16）。四条各自独立收口，本组**不再整体结项**。

### 1.K Node 2 因子校准后续（2026-11-16）

**2026-12-05 冻结封存**：P-1～P-4 随研究线封存，不再排期。相关文档已移入 [`archive/node2_node6/`](archive/node2_node6/)。红线见 [`RESEARCH_REDLINES_AND_ASSETS.md`](RESEARCH_REDLINES_AND_ASSETS.md)。

Phase 1 三实验（[报告](archive/node2_node6/GOT_NODE2_FACTOR_CALIBRATION_20261116.md)）：强度因子在 57 日窗口
T+5/10/20 方向为负（composite IC −0.075/−0.127/−0.103），5 个候选权重臂 + inverse 的 top3/top5
CI95 下界全部 <0 → 不改 `STRENGTH_WEIGHTS`、不切生产。**Phase 5 扩史复核**
（[报告](archive/node2_node6/GOT_NODE2_PHASE5_REPORT_20261116.md)，581 缓存日 → train 58 / OOS 516）：
57 日结论**未在 OOS 复现**——上涨日 spread train −0.96% [−2.11,−0.06] → OOS +0.22%
[−0.13,+0.57]；TE IC train −0.120（FDR q=0.043）→ OOS +0.0004（q=0.751）；composite
train −0.079（q=0.130）→ OOS +0.008（q=0.751）；OOS top3 所有臂 block CI95 下界 <0、
`shortlist_eq` ≈0 → 无臂过闸。**闸门栈债务不为零但未变**：现有闸门仍标定在同一分布上，
Phase 3 消融的触发条件「因子换血后阈值证据过期」不成立。

- **P-1（待下一轮）**：寻找正 IC 排序因子（反转/低波动/资金/催化），gate = OOS top3 超额
  block CI95 下界 >0 且 BH-FDR q<0.10；57 日负 IC 只作训练窗线索，不再据此调权重或 `PRE_RANK_K`。
- **P-2（依赖 P-1）**：Phase 3 闸门消融（清单见校准报告 §9）。
- **P-3（观察）**：launch 降级观察后，生产相位链下 launch 前向超额 CI95 下界 >0 再恢复接线；
  Phase 5 未重测 launch（本轮覆盖因子/权重/time_weight）。
- **P-4（provisional）**：`GOT_NODE2_TIME_WEIGHT_RANKING=0` 维持关闭但未转正——代理链
  paired T+5 train −0.82% [−1.58,−0.15] → OOS +0.08% [−0.30,+0.46]；生产锚链 top3 仅
  1/58 日改变（检验无效力）。复验期限 = 归档候选集扩到全量 analyzed 板块后的生产 A/B；
  不复现负贡献则恢复 `=1`。

---
## 2. 0902 报告 15 项的**处置表**

`archive/GOT_0902_audit_report.md` 的 15 项，逐条给出真实处置。
**本表取代原先的「10 项未修」**——那 10 项里有 4 项实为「待退役」（修了会随 §6.1 删除而消解），1 项已改归属，1 项降级为口径标注，2 项挂起，1 项明确延后，只有 1 项是真的未排期。

> **2026-09-26 收口更新**：A6 阶段 2 落地后复算（`check_audit_claims.py`），原「待退役」4 项处置已逐条更新——P0-1 / P0-2 随退役消解，P0-5 自愈，P2-1 因 T5 对齐层接线后重判保留而**不再随退役消失**，改挂起待裁决。

| 编号 | 级别 | 现象 | 处置 | 出处 |
|---|---|---|---|---|
| **P0-1** | 立即 | `capital_check="divergent"` 是死分支（生产端从不 return，消费端 4 处检查它） | ✅ **已随退役消解**（2026-09-26） | 阶段 2 已删 `_cross_check_capital` + `_divergent_threshold` + 阈值常量（§4.2 动作 1）。`divergent` 现由 glue `capital_read=low` 产出，0917 起 6 个归档日有触发（20260924=22 条）——原「死分支」症状已不存在。`check_audit_claims.py` 仍记 INEFFECTIVE 系旧声明指标形状消失，证据行已消歧（见 §4.2） |
| **P0-2** | 立即 | `confidence` 恒 0.7——三个加分项全悬在 #1/#2/#3 上（`aggregator.py:790-800`） | ✅ **已随退役自然消解**（2026-09-26 复算） | 阶段 2 后 confidence 分布：规则侧基础 0.5 / 0.5+0.2，glue 命中板块取 `st.confidence`。20260924 实测 `{0.5:8, 0.55:8, 0.6:5, 0.65:4, 0.7:3}`，0.7 占比 10.7%（<50% 阈值）——塌陷解除，脚本判 EFFECTIVE |
| **P0-3** | 立即 | 粮食概念 -4.26% 仍 `active_mainline` A 档 | ✅ **已生效** | — |
| **P0-4** | 立即 | 液冷服务 tier=S 却标 exhausted | **不修（行为正确）** | 走 exhausted→active 回归路径，弱反弹不触发是正确行为 |
| **P0-5** | 1 周内 | `ambush_pool` 全被闸门拦死（8 个埋伏板块 → 池空） | ✅ **已自愈**（2026-09-26 复算，待负责人确认了结） | 原归因「闸门判据即 §6.1 #10/#11，随退役消失」已作废——接线后重判 T5 对齐层**保留**（§4.2）。实际走势：近 12 归档日池规模 0–5（0914=3、0915=5、0921=1、0923=1、0924=1），「池空」症状不可复现；归因是上游候选质量改善还是运气，不追认 |
| **P1-1** | 1 周内 | 持仓股 `name == symbol`（600250 / 605566） | ✅ **已补（2026-09-28，搭批 5 后小尾巴）** | OPEN-D8 结：`portfolio_decision.py` 新增 `_resolve_holding_name`（静态方法），在 `_score_holdings` 两处消费点（L567/L598）兜底——`name` 为空串或等于 `symbol` 时走离线股票索引 `src.data.stock_index_loader.get_index_stock_name`（进程内 lazy 缓存、无网络，实测 600250→南京商旅 / 605566→福莱蒽特）；不可用则回退原行为返回 symbol。**仅消费侧兜底、不动 `PortfolioService` 源头**（源头被 webui 共享）；`name` 无计算副作用（仅展示/日志/归档），R-C3 锤点逐位不变（verify 20260910：0 FAIL）、`test_holding_name_fallback.py` 5 例绿。❗ 计划原写“查 `a_share_codes.json` 代码→名称映射”不成立（该文件为纯代码清单无名称），改用现存离线索引 |
| **P1-2** | 1 周内 | reasoning 中同一板块出现 ×3 | ✅ **已生效** | `portfolio_decision.py:1526-1535` `seen_canons` set 去重（D-P7）；⚠️ 原「代码未去重」的记载已过期 |
| **P1-3** | 2 周内 | 50 只热股 `mention_count` 极差 <3%，无区分度 | ✅ **已落地（2026-09-28 核实）** | D-P8：`mention_source` 标注字段已写入生产端——`sentiment_analysis.py:805` eastmoney / `:836` xueqiu（常量 `MENTION_SOURCE_EASTMONEY/XUEQIU` L50-51），展示侧 `_format_mention_display`（L843-847）按源分支渲染；**数值不动**（仅口径标注） |
| **P1-4** | 2 周内 | `associated_sectors` 50/50 全空 | **重判：闲置口径，非待查**（2026-09-28） | OPEN-D2：原「是否真无可靠数据源」重判为「字段仍空但闸门已旁路」——G2 注意力闸已于 audit_20260922 Q2（09-23）改用 `SectorContext.ths_hot_sectors`（`aggregator.py:3136/3172`），生产端 `sentiment_analysis.py:804/835` 仍写空列表；口径标注已落（schemas `HotStock.associated_sectors`），字段保留仅为归档兼容 |
| **P1-5** | 2 周内 | `reasoning.md` 中 Node 7 段出现 ×2 | ✅ **已生效**（见下注） | D-P6 → 并入 A-P0-8；`archive.py:642` 覆盖写 |
| **P2-1** | 按需 | `affected_sectors` 不区分正负面 | ✅ **已拍板 #8a（2026-09-28）：不升级 `list[dict]`，明示「不区分正负面」为长期口径** | 口径声明已落三处：`schemas.CatalystEvent.affected_sectors` 描述 + `aggregator._group_events_by_sector` docstring + `catalyst_calendar._align_events_to_sectors` docstring（翻案需同步改这三处，见 §7 #8） |
| **P2-2** | 按需 | 催化剂日历膨胀至 92 个事件 | **症状消失，无归因** | — |
| **P2-3** | 按需 | `current_position_ratio` 被 `min(1.0, raw)` 截断 ⇒ 26 个归档日中 **13 天 `buy_budget = 0`**，一笔都买不了 | ✅ **已落盘 `raw_position_ratio`（排期批 3.1，2026-09-28）** | OPEN-D9：截断不可证伪已解——`portfolio_decision.py:392` 旁落 pre-clip 原值（`schemas.PortfolioRiskAssessment.raw_position_ratio`，Optional）。**仅留痕不参与判定**（单测 `TestRawPositionRatio` 3 例锁定：截断日 raw=1.3/current=1.0、未截断日 raw==current、raw 不影响 position_limit/stop_loss）；新字段按 #5a 先例应移出 R-B8 不变组。历史 13 天无法回填（旧归档无该字段），自下一次生产起可证伪 |
| **P2-4** | 按需 | "其他"家族成垃圾箱 | ✅ **已生效** | "其他"占比 40.0% → 34.4%（**⚠️ 与 §7 #9 /【架构计划】WI-P2-4（解禁事件）同号不同物，勿混**） |
| **P2-5** | 按需 | 破位信号不落盘，状态机决策无法离线复现 | ✅ **已生效** | 09-14 落 `break_signals` 83 条 |

> **⚠️ P1-5 的「已生效」与 `check_audit_claims.py` 的判定相反，本节以归档为准。**
> 脚本判 P1-5 为 `INEFFECTIVE`，理由是"修复代码尚未产生修复后归档，20260904 仍可复现重复"。
> **该理由不成立**：修复于 commit `8ad119b`（**2026-09-12**）落地，而 `20260914` 是修复后归档，
> 且当日**至少运行 2 次**（旁证：`node4_events` 中 `mention_count=1` 而 `mention_count_run_based=2` 的事件），
> 其 `reasoning.md` 中「Node 7」仅出现 **1 次**。逐日实测：
>
> ```
> 0827:1  0828:1  0831:1  0901:1  0902:0  0903:1  0904:2←修复前  0907:1  0908:1  0909:1  0910:1  0914:1
> ```
>
> 0904 的 ×2 是修复前归档；09-07 起无重复。脚本把**修复前的历史归档**当成了修复失效的证据。
> 因此 **R-D1 的正确读数是 8，不是脚本输出的 9**（差 1 即 P1-5）。脚本缺陷见 §9。
>
> **2026-09-26 收口复算**：A6 阶段 2 落地后重跑，脚本 `unverified = 7`（P0-1 为退役后形状消失的残留计数，见 §2 表）。剩余 6 项均有归属（见 §2），R-D1 作为 burndown 已从 10 降到 7，本身不再阻塞任何验收。

**统计**（2026-09-28 小尾巴轮后）：已生效 8（P0-3 / P1-2 / P2-4 / P2-5 + 随退役消解 P0-1 / P0-2 + **P1-1 已补** / **P1-3 已落地**）+ 不修 1（P0-4）+ 症状消失 1（P2-2）+ 自愈待确认 1（P0-5）+ 已拍板结案 1（P2-1 #8a）= **12 项了结**；
挂起 2（P1-4 重判闲置口径 / P2-3）= **2 项各有归属**；**真·未排期 = 0**。（本轮回改：P1-1 搭批 5 后补上消费侧兜底、P1-3 核实 `mention_source` 生产者早已在位——两项转「已生效/已落地」。）

---

## 3. OPEN 挂起项汇总

### 3.1 主文档（`archive/agent_glue_plan_0903.md` §9）

| # | 项 | 要点 |
|---|---|---|
| OPEN-1 | 仓位链路 | 4 条已验证事实：W1 仓位超限无减仓路径（不减仓反而继续买入）；W2 两阶段结构已存在，只需给 Step 1 补卖出来源；W3 `total_equity` 与 `accounts[0]` 口径不一致（5 处）；W4 从 `reasoning` 字符串解析板块名的脆弱耦合。**〔排期批 4.1 已实施 W2/W1（2026-09-28）〕**：`portfolio_decision.py::_allocate` 新增 **Step 1.5 组合层超限强制减仓**——Step 1 卖出后仍超 `position_limit` 时按综合分升序削最弱持仓回落至上限，**复用 Fix 3 宽限**（消费 `UnifiedScoringResult.sector_drift_grace` 标记跳过宽限持仓，不解析 reasoning 串→不触 W4，防 688598 式误卖）；W1「超限反续买」闭环（`over_limit_forced` …时 Step 2 `buy_budget=0`）。**三态开关**（仿 `ENABLED`+`SHADOW` 双开关惯例，本项风险最高，先观察再转正）：**`GOT_SELL_SOURCE_ENABLED`（生效，默认关）=真减仓**；**`GOT_SELL_SOURCE_SHADOW`（影子，默认开）=每日跑减仓检测、结果落 `PortfolioDecision.sell_source_shadow` 观测字段（`{mode, excess_value, planned_trims, grace_skipped_symbols…}`）但不写 allocation/不改 `sell_proceeds`/`over_limit_forced`→ 决策逐字节零改动**（新增观测字段按 raw_position_ratio/#5a 先例移出 R-B8/幂等不变组、按设计 SKIP）；两者皆关时 Step 1.5 整体跳过。（2026-09-28 修正：初版误将「默认关」当作「影子观察」，实为整步不进=零观察零作用，属写了不跑的死分支，违反本仓对产而不用字段的清理口径→ 改为真影子默认开。）单测 `tests/test_sell_source_over_limit.py` **11 例**（生效 3 + 评审边界 4 + 影子 2 + 全关 1 + 默认影子 1）全绿。**〔评审后修复 2026-09-28，CodeReview 实证〕**：①Critical——Step 1.5 候选未排除 Step 1 已 sell/reduce 标的且取原始股数 → 重复卖单 + sell_proceeds 虚增（污染 enabled 决策与 shadow 读数双向）→ Step 1 现维护 `remaining_qty` 真相，Step 1.5 削减量一律按剩余敞口计；②零股（<100 股）被 `max(100,…)` 抬回一手致负 target_quantity → 去掉 max，按 `min(ceil(…), remaining)` 整笔清仓；③W1 回补抑制被整手向上取整尾差击穿（`position_gap>0` 抢先，elif 永不进）→ `over_limit_forced` 提为 Step 2 前置短路。**转正门槛**：上述修复仅为计算正确性；多账户/外币口径（W3）仍为 `GOT_SELL_SOURCE_ENABLED=1` 的硬前置（现仍用聚合 excess 削 `accounts[0]`）；修复前影子期读数的 planned_trims 含重复标的，不可作标定输入。**W3/W4 仍单独立项（不在本批）** **〔2026-10-15 B 门拍板：W3 GOT 侧聚合视角已落地（B1-b）〕**——`portfolio_decision.py` 新增 `_all_positions(portfolio)` helper（遍历 accounts 累加 positions、symbol 重复取先现者、单账户与 `accounts[0]` 等价），四处错配读法（`_estimate_current_drawdown` / `_score_holdings` / `_close_thesis_snapshots` / `_close_ambush_snapshots` / `_allocate` 中 4 处 positions 侧）全部改走合并视图；`total_*` 本就全账户正确未动；PortfolioService 不改（webui 共享真相源，裁决稿 O4）。**W3 的「多账户合并视图」已闭环**；W4（reasoning 串解析）与外币折算口径仍开放，`GOT_SELL_SOURCE_ENABLED` 转正前请复核本条「硬前置」是否已被本项满足 |
| OPEN-1b | `REFINE_MAX_SECTORS` 混合口径 | `REFINE_MAX_SECTORS=20` < 0903 confirmed 24 ⇒ 至少 4 个板块从未进入 LLM 视野；D5 后 glue 视野=全部候选，混合口径自动消失，但 narrative 分支仍用该上限 |
| OPEN-2 | 情绪面信号只到展示层 | `contrarian_signal` / `trading_signal` 不进入仓位公式也不进入准入判定，纯展示态。**〔2026-10-14 承接 §1.J 三：`SentimentContext.sentiment_dispersion` 并入本条一并裁（同一函数 `sentiment_analysis.py:983` 的三个出口，分开裁决会互相矛盾），backlog §1.J 不再单独挂号〕** 接线前置（本条一并回答）：须先把「数据不足兜底 `0.0`」与「真·高一致 `0.0`」拆成两态——46 日实测 dispersion 全落 0.087–0.104、判据线 0.35 从未逼近，未拆态前接进任何公式都是把缺数据读成见顶信号。**〔2026-10-15 负责人拍板：出分析稿〕**——分析稿须一并裁三出口（`sentiment_analysis.py:983` 返回体 `contrarian_signal`/`trading_signal`/`sentiment_dispersion`），先做 0.0 三义拆态（无数据 vs 真·高一致 vs 缺列）再谈路由设计；`dispersion` 近似常量（0.087–0.104）本身即接线前置证伪项 **〔2026-10-15 分析稿已出：[`plans/OPEN-2_情绪三出口分析稿_20261015.md`](plans/OPEN-2_%E6%83%85%E7%BB%AA%E4%B8%89%E5%87%BA%E5%8F%A3%E5%88%86%E6%9E%90%E7%A8%BF_20261015.md)——53 日实测 trading_signal 零消费且 contrarian 档从未触发 / contrarian_signal 活源仅 stage_state（消费点 2 处直读）/ dispersion 45 日全落 [0.087,0.102] 判据线 0.35 物理不可达（全截面 CV 结构性常量）；建议「删 trading_signal + 瘦 contrarian_signal 归并 stage_state + dispersion 拆态留观」，处置归负责人〕** **〔2026-10-15 拍板：删 `trading_signal`（53 日零消费）+ 瘦 `contrarian_signal` 归并 `stage_state` + `sentiment_dispersion` 先拆「无数据/真·高一致」两态留观〕**——接线（若有）等拆态落地后再议；本条处置即结案形态，实施归下轮 WI **〔2026-10-15 已实施：schemas.py 删 `trading_signal`/`signal_confidence` 两字段 + 新增 `sentiment_dispersion_state`（no_data/normal/high_consensus，None 缺省）；`contrarian_signal` 归并 `stage_state.contrarian_alert` 单一来源（run() 不再消费 dispersion 触发分支，兼容键留观期保留）；`_classify_reflexivity` 收窄至只回 stage（置信度三常量随载体删除退役）；11 测试文件 kwarg 清理 + old-json 兼容测试保留；回归 21+35+174 passed〕** |
| OPEN-3 | exhausted 判定与当日涨幅 | 原依据的 `one_day_drop` 已于 0902 P0-3 移除，需按现行 4 条判据重新评估 |
| OPEN-4 | `INDEX_CONFIG` 权重配对三重缺陷 | X1 `zip` 静默截断 + 分母不归一；X2 原方案修法会直接踩坑（X1 是硬前置）；X3 两套 key 空间无校验；X4 降级到单指数时"一致性"恒为真 |
| OPEN-5 | 数据完整性自检 | Y1 `missing_fields=[]` 硬编码恒空；Y2 `crowded_families` 无消费者；Y3 `lifecycle_state` 全 null；Y4 F1-8 只打通一个字段 |

### 3.2 A 层（`archive/got_run_model_plan_0911.md` §7.2）

- **OPEN-1** 进程级互斥（0910 run#3/#4 时间重叠）→ 建议**本轮不做**，仅 A-P0-8 降一半风险
- **OPEN-2** 可复现性（`meta.git_commit` 不代表运行时代码；LLM 非确定）→ 建议落 `git_dirty` + `prompt_hash`
- **OPEN-3** `mention_count` 口径切换 → 建议双写一天，比对分布无位移后切
- **OPEN-4** 15:00 不是"日线走完"唯一判据 → 先用墙钟

### 3.3 C 层（`archive/got_layer_c_plan_0911.md` §7.2）

- **OPEN-C1** `transition_count` 时间炸弹（约 2026-09-25）—— ✅ 语义缺陷已随 §7.1 实施修复（改统确认切换事件，不再依赖输出值存量）；阈值 5 未重标（原建议③），继续观察。**【已拍板 OPEN-C1a（2026-09-26）】**：接受「不区分正负面/暂不重标」风险并维持阈值 5，待 C-P12 样本齐后与 C-P13 同批重标（当前样本 <40 交易日，重标无数学依据）。**【样本更新（2026-09-26）】**：C-P12 A/B 各 9 天矩阵已齐，可作为重标输入；但 glue 样本窗（0901–0914）仍 <40 交易日，OPEN-C1a「暂不重标、继续观察」判定不变
- **OPEN-C2** M3 人工流程未定义 —— ✅ **流程已定义（2026-10-06）**：新建 `scripts/build_m3_review_package.py`（离线只读，**不代判**）把【C 层计划】§7.2 建议口径钉成代码：按日分层抽 10（回收 5 + 冲突 3 + 随机对照 2，seed 固定、逐日独立子流可复现、**池不足只记缺口绝不跨层补齐**）+ 判据三档（强/弱/无关系）+ 一档兜底（无法判定，不计分子也不计分母）+ 计分（误配率=无关系/已判，glue 弃权与双空不入分母，因 §8.1 定义 M3 只针对「给出了归属」的行）+ 红线与转正（单日≤15%、末尾连续 5 个抽查日）。**口径可比性硬约束**：分层口径对难点超采、读数偏高。**（原写「转正必须 `--sample-mode full`（§8.1 每日全量）复跑」——该前置已于 2026-10-06 负责人裁决作废，见本条末尾）**抽样与类别判定复用现有审核工具 `export_glue_family_audit.py` 的 `discover_days/load_day/classify`，不另写第二套口径。**评审包已产（as_of 2026-10-06）**：5 归档日（0923/0924/0928/0929/0930）候选 120 行 → 抽 36 行（回收 25/一致 10/推翻 1），**重要提醒：推翻（冲突）层 5 日合计仅 1 行**，OPEN-C2 设想的「冲突 3」当前无样本可抽，M3 主战场实为「其他回收」层；另有 55/120（46%）glue 弃权不入分母。**【首次终审已完成（2026-10-06）】**：负责人逐行判完 36 行，误配率 **2.8%**（无关系 1 / 弱关系 4 / 强关系 31）、Wilson95 [0.49%, 14.17%]、逐日连续 5 日达标 `status=met`；唯一误配（低空经济→智能驾驶，两个抽查日稳定复现）已对症收口（军工族新增关键词 "低空"，依据：`aggregator.py:1075` 任务2 只对落「其他」的板块有裁量权，规则侧命中后 glue 不再介入）。**【M3 结案转正（2026-10-06 负责人裁决）】—— 本项已结**：直接采用分层终审读数 2.8% 作验收，**放弃 §8.1 的 `--sample-mode full` 复跑前置**。裁决依据是实测不是嫌麻烦：分层样本难点（回收+推翻）占 26/36＝72.2%，而总体仅 36/65＝55.4% ⇒ 2.8% 是**偏高**读数（拿偏高读数作验收属保守方向，不会把差的说成好的）；按层外推全量口径 ≈2.2%，两读数同处 15% 红线内且与红线差一个数量级，复跑不改变结论（早前说「全量≈120 行判不动」是高估了：120 是含 glue 弃权/双空的总候选，真正分母 65 行/5 日＝日均约 13 条，本就在 §8.1 自己的 ≤10 分钟/日预算内，日后想补随时可补）。**结案后的两条尾巴**（均不阻本项）：① stratified 降为日常预警且天然偏高（单日 1 条无关系即 14.3% 贴线，全量口径仅 7.7%）⇒ 破线需人工复核、不自动回滚；② 真正的残留风险在统计功效不在口径：n＝36，Wilson95 上界 14.17% 仅勉强压线，弱关系堆积 4/36＝11.1%（prompt 收紧信号）本轮未处理。本项只结 M3：glue 已于 2026-09-17 A6 转正在线，不动任何生产开关；M1/M2/M4-a 仍是未达的水位监控项。读数、机制发现与结案论证见【verification】§6 与【架构计划】§11.8；`build_m3_review_package.py` 三处口径文案已同步，并有守卫测试 `test_process_note_records_promotion_decision` 防前置被写回去
- **OPEN-C3** ~~`persistence_regime == "low"` 恒真~~ → ~~更正（2026-09-28 实测）：是永不触发死分支，非恒真~~ → **二次更正（2026-10-10 复核实测）：「死分支」判定本身有误，分支是活的，简报与 0928 取证均测错了字段**——
  - 0928 简报 F3/F4 称「生产端从不写 `persistence_regime`、48 归档日全 `<absent>`」：实测错误。`sentiment_analysis.py:229` 自 03bb3d1（2026-08-28，v2.1）起就写 `result.persistence_regime = persistence_regime`（`_compute_ar1_persistence`，AR(1)≥20 日历史即产出 high/low/medium）；F4 测的是 `market_regime.persistence_regime`（`MarketRegime` schema 根本没有该字段），而分支实际消费的是 `sentiment.persistence_regime`（`_detect_cross_node_temporal_signals` 内 `getattr(sentiment, ...)`）。
  - 实测铁证：`data/got_daily/*/sentiment.json` 0827/0910/1009 `persistence_regime` 均为 `"low"`；`cross_node_signals` 中 `range_reversal` 信号在 **18 个归档日**（0827–0924）真实触发，`component_evidence.persistence_regime="low"`；`monitoring.json` node5 `persistence_regime_history` 自 0923 起连续 7 日 `"low"`。
  - 处置改判：**不删分支（删了会丢一个已验证可触发的真实信号）**。真正待办缩小为：① 0928 简报撤稿或在文首加「事实链 F3/F4 被推翻」更正头；② 下游是否消费 `range_reversal`/`short_term_reversal`（现仅 `archive.py:564` emoji 渲染，无决策消费）归负责人裁决——保留观测信号 vs 接入决策面，均无需动 Node 5。**✅ ② 已拍板（2026-10-15 负责人：维持观测面）**：`range_reversal`/`short_term_reversal` 暂不接决策面，等 §7 #14（regime 豁免键，已拍 ④ jump penalty）与 #16（cross_node 路由，等 E1 攒读数）落地后一并裁路由——range_reversal 的消费语义（反转→缩仓位 or 路由到风控阶段）取决于 regime 口径修复后的信号质量；期间继续 emoji 渲染观测。① 简报更正头待办不变
- **OPEN-C4** M1 的信息量到底多大 → 由 C-P12 曲线回答，**不预设**——✅ 曲线已产出（2026-09-26）：M1′ A 均值 43.6% vs B 均值 39.0%（B 反低，因任务1 强制 low 垫底拉低均摊）；具体信息量判读归负责人
- **OPEN-C5** `agent_glue.json` 的当日覆盖语义与回填产物是否同语义
- **OPEN-C6**（C-P13 阶段1 登记，2026-09-27）L1 的 K 值与 L5 的 τ 需在回放矩阵上联合网格标定（cp13 笔记 OPEN-1）——阶段1 初值 `GLUE_L1_TOP_K=12` 待矩阵标定；τ 标定属阶段2（L5 校准置信度），C-P13 红线 0.6 在阶段1 仍无真实概率可标
  - 2026-09-27 L1 冒烟（cp13_l1_smoke.py）：K=12 时 0903「房贷信贷」top-K 混入 0.251 噪声「短剧游戏」（真实相关项银行 0.439，分数分布自然截断带 ~0.27-0.30）；K=8 两病例全过且 0910 漏挂病例不误伤 → 默认值已降为 8，矩阵跑批后做终标定
  - **【阶段2 收口（2026-09-28）】**：realized 收益率口径标定 confidence 红线 τ = **证伪关闭**（19 天池 alpha≈0 / conf rho −0.06 / CoVe kept−dropped 仅 0.04pp，详 `docs/got/archive/cp13_phase2_closeout_20260928.md`）；**红线不采纳，K 终标定与 τ 一并随阶段1 休眠推迟**。纠偏：confidence 非无用——阶段1 人工 M3 显示 conf≥0.70 全真、牵强全≤0.50，尺子应换成 M3 归属口径（非收益率）再标。解冻条件见收口纪要 §6。**【裁决（2026-10-14）】**：M2 修正与 M4-a 红线重标定**随本项（C-P13）一并休眠**，解冻同 §6 条件；M1/M5/M6 降为「已上线层水位观测」继续，M3 已结案转日常预警；**M1–M6 不再作为整体捆绑**（glue 已于 2026-09-17 A6 转正在线）。分流详情见【verification】§3「10-14 裁决」块。
- **OPEN-C7**（C-P13 阶段1 登记，2026-09-27）接地管线调用成本（cp13 笔记 OPEN-3）——阶段1 实测口径：每日 ≈ 1 次 base glue + 事件数次 L2（got_cp13_l2_generate）+ ceil(relations/10) 次 L3（got_cp13_l3_verify），待 0901–0914 矩阵跑批后用 `get_llm_usage_summary(by_call_type)` 回填实际量；仅回放可接受，生产化前需重新评估
  - 2026-09-27 矩阵跑批实测回填（llm_usage DB 当日分列）：L2 **583 次**/547.9k tokens（事件量实测 20-120/日，高于 20-40 预估，0903 达 120）+ L3 **67 次**/89.4k + base glue 9 次/174.1k，合计 659 次/~811k，略超计划预算 <600（+10%）；墙钟 ~11 分钟（L2 并发 4 + embedding 按日缓存）；详见 `docs/got/archive/cp13_stage1_matrix_20260927.md`

### 3.4 D 层（`archive/got_layer_d_plan_0911.md` §7.2）

OPEN-D1（P2-2 界点归因）、OPEN-D2（`associated_sectors` 是否真无可靠数据源）、OPEN-D3（`CATALYST_CONFIDENCE_GATE` 校准样本 → 🧾 **取证表已产出（2026-10-06）**：`scripts/calibrate_catalyst_confidence_gate.py` 只读取证（分箱质量/门槛模拟/归档漏斗 reason/分类质量），产物 `reports/catalyst_confidence_gate_forensics_YYYYMMDD.md|.json`（reports/ 不入库）——初读：减基准超额胜率随阈值 0.50→0.80 极差仅 3pp、方向正确率（净化）反而 44%→34% 倒挂 → **现 confidence 分值对兑现质量无实质区分度**，取值/改结构归负责人（联动 OPEN-D10）；**本次仅取证不改值**（glue_consumed 9<10 交易日）、OPEN-D4（`AMBUSH_SCORE_FLOOR=0.30` 来源与带宽）、OPEN-D5（蓄水池驱逐规则 FIFO vs 质量）、OPEN-D6（P2-3 `raw_position > 1.0` 语义）、OPEN-D7（正式池水位目标取值，暂定 `(2,6)`）、OPEN-D8（P1-1 新归属，排在下一批）→ ✅ **已结（2026-09-28 小尾巴轮：`_resolve_holding_name` 消费侧兜底落地）**、OPEN-D9（`current_position_ratio` 截断不可证伪，建议落盘 `raw_position`）

- **OPEN-D10**（P1-1 取证时发现，2026-10-06）`direction` 字段语义污染致方向准确率系统性伪低：
  `catalyst_config.GLOBAL_TO_A_SHARE_MAP` 的 `direction` 存的是**漂移类型词**（`drift`/`fade`/`binary`），
  而 `catalyst_realization._check_direction`（L742）只认 `positive`/`negative`/`binary`，其余恒 `return False`。
  实测污染 464 条已兑现样本中的 **162 条（35%，conf=0.8 整档 149 条几乎全在列）**：
  原始口径方向准确率 **29%** → 净化后 **44%**（有效样本 302）。
  ❗ **副作用**：`scripts/calibrate_catalyst_params.py`（T4）按 `direction_acc < 0.5 → 建议降门槛至 0.60` 分支，
  属该缺陷导致的**伪结论**，不得采用（新脚本已按净化口径重算并标注）。
  待拍板二选一：① 修源头（映射表 `direction` 改 positive/negative/binary，`category_tag` 已是类型位）；
  ② 修判定（`_check_direction` 补 drift→正 / fade→负 分支）。**两者均改变已有统计读数**，
  属新 WI（不并入 P1-1 门槛标定），修后需回填重算 P6 兑现报表。**〔2026-10-15 拍板：选 ① 修源头（映射表 `direction` 改 positive/negative/binary，漂移类型由 `category_tag` 承载）〕**——**〔拍板核对：源头修复已先于拍板落地于 commit `5a4f29f`（2026-10-11 外网对标项二）：GLOBAL_TO_A_SHARE_MAP 13 条重标 + narrative prompt 枚举收窄 + drift/fade→binary 守卫 + `scripts/migrate_direction_semantics.py` 存量迁移（catalyst_events 19 行 + catalyst_realizations 280 行 → binary）；库内现 771 行 direction 全净零残留，修后报表重算 39.4% 见 2026-10-15 实施轮修订行〕**
  **✅ 已实施（2026-10-15）**：源头净化实落 commit `5a4f29f`（2026-10-11），`catalyst_config.py:17-20` 载 OPEN-D10 字段分工注记
  （direction=价格方向 / category_tag=漂移类型，正交不得混用）；`_check_direction` 与 `_determine_pead_direction` 均认三值。
  库内回填验证：`catalyst_realizations` 771 行 direction **全净**（binary 364 / negative 179 / positive 228，drift/fade 残留 0），
  含修复前创建的 735 行（P6 tracker 每日 upsert 已自动重写，663 行 updated_at>created_at）；
  `catalyst_events` 表同步全净。`drift_direction_correct` 快照 vs 净化重算 **零失配**（523 realized）。
  修后报表（`reports/param_calibration_20261015.md`）：整体方向准确率 **39.4%**（206/523，90 日窗）；
  10-06 取证口径 44%（464 中 302 有效）与本次 39.4% 均为净化语义，差异来自样本窗口不同，非语义残留。
  附带修 `calibrate_catalyst_params.py` 展示缺陷：`by_source_type` 行的 direction_accuracy 单元格旧代码
  `.get('direction_accuracy', 0)` 恒渲染 0.0%（`_group_stats` 从不产该键），新增 `_per_source_direction_accuracy()` 按净化口径重算（forward 39.4%）。
  报告「降门槛至 0.60」建议仍属 T4 伪结论禁用；gate 裁决按 OPEN-D3 联动延后（A9）。**联动 OPEN-D3**：confidence gate 取值/改结构的裁决延后到 A8 落地+报表重算后（现曲线被污染：162 误判样本 conf=0.8 整档占 149，倒挂 44%→34% 主要由此贡献）

### 3.5 B 层（`archive/got_layer_b_plan_0911.md` §7.2）

OPEN-B1…B7 —— 见 §1.B。

---

## 4. A6 转正与退役

### 4.1 阶段 1 · 接线（2026-09-17 已完工）

**背景**：8 交易日影子期实测 glue 相对规则侧 M1 +25.5 pp / 13.1×、M6 +31.4 pp，M4-b/c 7/7 PASS；0915 归因为 Node 2 上游故障（`sector.frame_groups=0` → glue `S2_parse_failed`），不计入降级样本。项目负责人裁决直接转正。

**已完成项**：

- ✅ 新增 `GOT_A6_ENABLED`（`src/got/catalyst_config.py`，默认 `true`），`AGENT_SEMANTIC_GLUE_SHADOW` 默认翻为 `false`
- ✅ `_build_sector_intel` Pass 1.5 新增 `_apply_glue_override_to_raw_data`，以 `_GLUE_CAPITAL_READ_MAP` / `_GLUE_NEWS_READ_MAP` / `_GLUE_SENTIMENT_READ_MAP` 三套词汇直接替换 `composite_score / capital_check / news_check / sentiment_check / confidence`；`glue.degraded_sectors` 保留规则侧兜底
- ✅ 4 个消费点接线：`run()` 中 `refine_events_map` 改走 `_glue_aware_events_map`（含 `code_to_name` 反查）；`_llm_refine_sectors` 在 `self._a6_glue_active=true` 时跳过 adjustments 分支（narrative / cross_sector_risks 保留）；`_deterministic_catalyst_promotion` 自动跟随 glue-aware events_map；`_synthesize_mainline_endurance` 新增 `glue` 参数 + family_name 三级优先（`glue.families[code].family` → `intel.frame_group` → `intel.sector_name`）
- ✅ E2 公式：`MainlineEndurance.family_resonance` 分母从固定 50.0 改为当日家族 `std_dev` P90 自适应归一化（P90=0 时 fallback 50.0）
- ✅ 归档 schema：`UnifiedContext` 新增 `glue_consumed: bool` + `glue_status: Optional[str]` 两个字段，**不删除**任何现有字段（阶段 2 才删）
- ✅ 单元测试：`tests/test_a6_wiring.py` C1–C5 五个用例，行为面验收锚点 C3 替代 R-C7
- ✅ 回归：`pytest tests/ -k "node or got or portfolio or ambush"` 293 passed（排除 `test_discord_platform.py` 的 `nacl` 依赖问题，与本次无关）

**状态**: ✅ **已完工 (2026-09-17)** — 见 commit `91b64d2` 及后续整合提交

**保留项（阶段 2 前不动）**：

- `_cross_check_capital/news/sentiment` 三件套继续计算，仅结果不写入 SectorIntel（僵尸期）
- `SectorIntel.family_resonance` 字段保留（schema 兼容），下游 L2996-3003 / L3091 / L3124 / L3645 活代码仍读归一化后的 [0,1] 值
- `_llm_refine_sectors.adjustments` 分支代码本体保留，仅用 if 早退
- `AGENT_SEMANTIC_GLUE_ENABLED` 保留（阶段 2 前不能关，否则 glue 不跑就没数据）

> ✅ 上述「阶段 2 前不动」保留项已于 **2026-09-26 阶段 2 退役**全部删除（三件套僵尸期结束、`SectorIntel.family_resonance` 删字段、`adjustments` 分支本体删），详见 §4.2「已执行动作」。`MainlineEndurance.family_resonance`（E2 公式，与 `SectorIntel` 同名异体）保留。

### 4.2 阶段 2 · 退役（✅ 已执行，2026-09-26 负责人裁决提前跨过条件 2）

**触发条件**（原三条）：
1. 观察窗口 ≥ 3 个交易日 `glue_consumed=true`，且 `S1/S2` 降级率 ≤ 10%
   —— ✅ **已过（2026-09-26 核验）**：0917/0918/0921/0922/0923/0924 六个归档日全部 `glue_consumed=true` + `status=ok`，降级率 0%（0/30、0/34、0/28，无 degraded 取证文件）
2. 决策面结果无回归事故（Node 7 推荐 T+3 胜率相对 9 月基线不劣化）
   —— ⏩ **负责人裁决提前跨过（2026-09-26）**：条件 2 T+3 样本未收齐（首批可收日 0930 起）即执行退役。已有读数：0922 批 T+2 胜率 33.3% / alpha -0.72%（n=3，相对基线 28.1% / -1.67% 不劣化）。全局回退本已失效（`aggregator.py` run() 入口对 false/None/非 ok/degraded 全 raise），删除不损失活的安全网，故接受提前执行；取证脚本 `.review_tmp/backtest_a6_condition2.py`
3. ~~0924 前 `transition_count` 未跌破阈值 5（OPEN-C1 时间窗）~~
   —— ✅ **已移出（2026-09-26 负责人裁决）**：实测序列 10→9→8→7→5→5（字面擦边未跌破），但该指标不携带市场信息——状态机自 0827 接线以来零次真实切换（`previous_regime==regime` 恒等），读数完全由窗口滚动的历史残留决定（即 OPEN-C1 预告的时间炸弹）。按 §0.1 判定标准属缺陷红线（同 §9 谱系），移出触发条件；停摆根因专项见 §7 裁决 #7

**已执行动作**（`archive/agent_glue_plan_0903.md` §6.1 / §11.3）：
1. ✅ 退役 §6.1 三件套本体：`_cross_check_capital/news/sentiment` + `_lookup_capital_flow` + `_divergent_threshold` + `_parse_capital_flows` + `_extract_news_keywords` + 专用常量（`_NEWS_*`/`_CAPITAL_DIVERGENT_*`/`_CAPITAL_ALIGNED_MIN_YI`/`_UNRELIABLE_MATCH_TYPES`）全部删除
2. ✅ `_compute_sector_scores` 精简为「tech + lifecycle 修正」，`capital_check`/`news_check` 返回 `neutral`、`sentiment_check=missing`、detail 文案置「规则模式已退役」——漏命中/降级板块**放弃逐板块兜底**，改为 neutral 中性垫底（负责人裁决）
3. ✅ Pass 1.5 删 `rule_capital_check`/`rule_capital_detail` 留存；`_build_sector_intel_from_scores` 删对应传参；`schemas.py` 删 `SectorIntel.rule_capital_check`/`rule_capital_detail`
4. ✅ 删 `_llm_refine_sectors.adjustments` 分支代码本体（保留 narrative / cross_sector_risks）
5. ✅ 删 `_detect_glue_capital_mismatch`（Q8-A2）及其调用；D-P1 资金背离诊断 `_build_capital_divergence_info` 删除，`UnifiedContext.capital_divergence` 置 `None`（schema 字段保留，archive 仍读）
6. ✅ `GOT_A6_ENABLED`/`AGENT_SEMANTIC_GLUE_ENABLED`/`SHADOW` 开关保留为 fail-fast（置 false 直接抛错，不静默改行为）

**§6.1「删」清单接线后重判（防误删，均修正为保留）**：
- `_match_sector` / `_GENERIC_ROOTS`：仍供 `_lookup_flow_map`（吸筹确认闸门 `_check_accumulation_gate` 的资金流比对）消费 → 保留
- `_parse_sector_level_flows` / `_CAPITAL_CHANNEL_TERMS`：仍供 `_detect_family_capital_mismatch` 消费 → 保留
- `_group_events_by_sector` / `_lookup_sector_events` / `_extract_hot_sectors`：glue 事件供给 + 埋伏/蓄水池路径仍消费 → 保留
- `MainlineEndurance.family_resonance`（E2 公式）：保留；`SectorIntel.family_resonance` 全仓无读取方，已随本次删除

**回归**：`pytest tests/` got 域 248 passed / 0 failed；全量 3704 passed，25 failed 均为无关环境项（docker/nacl/pypinyin/network/config），无本次改动引入的失败。`tests/test_node6_glue.py::TestGlueCapitalMismatch` 随 `_detect_glue_capital_mismatch` 一并删除。

> ℹ️ 原阶段 1 观察期「不可提前删三件套」的告警已被负责人「提前跨过条件 2」裁决覆盖；删除依据是全局回退已失效 + glue 命中板块覆写后规则值本就丢弃，对命中板块零行为变更，唯一受影响者为漏命中/降级板块（改 neutral 垫底）。

### 4.3 「回滚开关」——⚠️ 2026-10-12 复核：**已无可用回滚路径**（本节原是一张错表，已按实装重写）

本节原写「`GOT_A6_ENABLED=false` 一个环境变量即回到影子期行为（glue 归档但不消费），零代码回退」，并配了一张三态表（true/false → 影子期；ENABLED=false → 完全禁用 `status=S6_disabled`）。**逐行核代码后：四个说法都不成立**：

| 开关组合 | 本节原称 | 实装（代码事实） |
|---|---|---|
| `GOT_A6_ENABLED=false` | 回到影子期（归档不消费） | `aggregator.run()` 入口 [`:259`](../../src/got/nodes/aggregator.py) 直接 `raise RuntimeError("glue 已转正，不允许关闭")` ⇒ **硬崩不是回退** |
| `AGENT_SEMANTIC_GLUE_ENABLED=false` | 完全禁用、`status=S6_disabled` | 同文件 `:1305-1306` 同一句式 `raise` ⇒ **同样硬崩**（S6_disabled 只存在于 replay/无候选路径） |
| `AGENT_SEMANTIC_GLUE_SHADOW=true` | 不消费 | 只在 `:1432` 打一行日志、`:1445` 给 `agent_glue.json` 加 `[SHADOW]` 标记；Pass 1.5 的 `_apply_glue_override_to_raw_data` 在 `:1562` **无条件被调用**，helper 内 `:1661` 的 `if not GOT_A6_ENABLED` 守卫根本走不到 |

**根本原因（为何连“拆了 raise 也算不上回滚”）**：规则侧三件套已随 **A6 阶段 2（2026-09-26）退役**，`_apply_glue_override_to_raw_data` 的 docstring 自述未命中/降级时“capital_check/news_check=neutral、sentiment_check=missing”⇒ 即便允许关闭，得到的也不是影子期而是**三件套中性垫底的退化态**。所以上文 §4.2 「单 commit 可回退」的准确含义只能理解为 **`git revert` 代码层回退**，而非运行期开关回退。

**因此（2026-10-12 负责人选 A：承认不可回滚）**：不改代码行为（保留 fail-fast 守卫是刻意的：宁叫 Node 6 响亮地失败，也不让它拿着中性值默默算错），只把注释/模板/本节改为真话：`catalyst_config.py` 两处注释 + `.env.example` 新增【A6 / glue 全家】登记块 + 本节 + `test_a6_wiring.py::TestC3` docstring 同步更正，并补一条 run() 级守卫测试锁住“false 即 raise”的真语义（防下一个会话又把这句谎言写回去）。

---

### 4.4 持仓板块漂移修复（2026-09-18 完成）

**背景**: 持仓股 688598 金博股份被误判卖出（板块名漂移导致买入理由丢失，落入 `sector_role not in ("mainline","ambush")` → sell）。

**Git 提交**: `20cba78ea46017773e0c192349c9232774af8ef6` (branch `fix/sector-drift-grace`, 2026-09-18)

**已完成项**:

- ✅ **Fix 1: 家族中继匹配** (`_family_relay_match`, `portfolio_decision.py:1848-1901`)
  - 板块名→normalize→frame_group_lookup→家族名→锚点板块
  - strength ×0.85 打折（避免虚高），weight=1.2
  - 过热降权继承接线（不可逃逸）
  
- ✅ **Fix 2: 买入论点快照** (`holding_thesis_snapshots` 表 + CRUD 方法)
  - 新表：`HoldingThesisRecord` (`storage.py:1257-1285`)
  - 写入：`_write_thesis_snapshots` (买入时 UPSERT)
  - 读取：`_load_holding_theses` (持仓分析时查询)
  - 关闭：`_close_thesis_snapshots` (卖出时标记 closed)
  - 强度打折：×0.75（比当日 boards 中继再低一档）
  
- ✅ **Fix 3: 卖出宽限** (`_drift_action_with_grace`, `portfolio_decision.py:2537-2595`)
  - Invesco 非对称门槛判定
  - 家族锚点 ≥60 → hold + 置观察
  - 家族锚点 [40,60)：首次 reduce，跨日 sell
  - 家族锚点 <40 → sell（不宽限）
  
- ✅ **可观测性字段** (`schemas.py:986-999`)
  - `sector_match_type`: direct/relay/thesis/fallback/none
  - `sector_drift_grace`: bool（家族宽限标记）

**测试验证**:
- 单测：`test_reverse_lookup.py` (3 用例) + `test_portfolio_decision_lot_rejection.py` (3 用例) = **16/16 PASSED ✓**
- 代码审查：家族中继逻辑正确，过热继承接线完整，五路径全覆盖

**根因修复**:
- 688598 金博股份误卖问题彻底解决
- 买入理由继承机制建立（前向从下一次买入开始积累）
- 漂移宽限窗口防止 whipsaw（Bethke 2026 证据）

**状态**: ✅ **已完工 (2026-09-18)** — 待生产验证后从 backlog 移出至 verified_completion_log

---

## 5. 后续 Phase

| Phase | 内容 | 前置 |
|---|---|---|
| **Phase 3b** | remote §8 分歧摘要 + SkillAggregator + RiskOverridePlan | **A6 之后**（同改 `aggregator.py` 聚合核心）。〔**排期批 5 §3 已落（2026-09-28，影子态）**〕：新建 `src/got/disagreement.py`（本地基座复用 `AgentOpinion`/`normalize_decision_signal` + SkillAggregator 式加权共识；11 类冲突分类=§8.2 显式 7 类 + 同维度补全 4 类（已标 TODO 待远端原文核对）；`RiskOverridePlan`；`memory=None` 退化等权）；aggregator 矛盾检测段旁挂 `GOT_DISAGREEMENT_SHADOW`（默认开·落 `conflict_summary_shadow` 观测不改既有检测/仲裁）/`GOT_DISAGREEMENT_ENABLED`（把 `decision_path_hint` 注入 T3 仲裁 prompt）；PD `_allocate` Step 2 注入 RiskOverridePlan（enabled+veto_buy→`buy_budget=0`，与 `over_limit_forced` 并列；`risk_override_shadow` 留痕）。**enabled 转正归负责人 + 需影子期读数**（计划 §9.3）。`test_disagreement.py` 14 绿；R-C3 十锚点逐位一致 PASS。**〔2026-10-12 A1 #4：本线不属持仓侧，转正门槛已定——≥10 个有效样本日（shadow present 且 `agent_glue.status=ok`）+ 按 11 类冲突分层抽查一致率 ≥80%（每类 ≥2 条，不足类用合成上下文并如实标注）+ 零条“应买入被判 veto_buy”；现 6 个有效日，差 4。详 [`verification.md`](verification.md) 影子五线表〕** |
| **Phase 4b** | remote §5 MarketThemeContext Step 2（mootdx 板块排名接入） | **A6 之后**；Step 1（模型定义）已完成。〔**排期批 5 §2 已落（2026-09-28，影子态）**〕：`market_theme.py` 增 `build_theme_context`（mootdx `get_board_quick_change` 批量自算，禁逐板 kline；三时框同向判 phase；失败回退 unknown 零行为）；builder 调用落 `orchestrator.py`（AggregatorNode 无 fetcher）；aggregator 组装段 `GOT_MARKET_THEME_SHADOW`/`_ENABLED` 三态消费 + `schemas.UnifiedContext` 两观测字段 + archive「🧭 市场结构」段。相关性验收脚本 `.review_tmp/cp4b_correlation_acceptance.py` 诚实 SKIP（enabled 转正前置）。`test_market_theme_step2.py` 11 绿；R-C3 十锚点逐位一致 PASS。排名源=mootdx（TickFlow 探测证不达标，见 §7/5b）。 |
| **Phase 4d** | remote §7 AlphaSift 选股引擎 | **A6 之后**（归零率基线重标 D-3）。〔**排期批 5 §4 部分落地（2026-09-28）**〕：✅ **4.1 归零率基线观测化**——`stock_screener.run_got_mode` 5 轮漏斗补 `funnel_stats`（actionable 板块数/0 只入选板块/逐轮存活数）落 GOT 归档，`ScreenerRunResult.funnel_stats` 观测字段不进判定（D-3 基线首次可落盘，需攒 ≥10 交易日）；✅ **4.2 快照源连通性取证**——`79.push2.eastmoney.com` 当前**可达未封**（见 verification.md §7.1），hotspot 因子无需降级、§1 申请清单联动不触发。⏳ **4.3 影子接线 + 2 周评估**未开工（前置=D-3 基线满 10 日）。`test_got_funnel_stats.py` 4 绿。 |
| **Phase 5b** | remote §10 TickFlow 数据源 | **需申请 API Key**〔key 已就位（2026-09-28），改能力探测批，见 verification.md §7〕：探测证 **TickFlow 不能作 4b 板块排名源**（概念 universe=0、`get_by_universes`/`klines.batch`=PermissionError，套餐权限所限）；`quotes.get_by_symbols` 个股实时可用（Phase 6/5c 候选）。mootdx 先行定案（拍板②）。 |
| **Phase 5c** | glue P1 调参 + OPEN-1 家族仓位 | **✅ 已拍板为本批主线（2026-09-28 排期）**，规格见 `archive/agent_glue_plan_0903.md` §P1（P1-1…P1-4）；⚠️ P1-1 分位重标需转正后 ≥10 交易日样本（预计 ~10-05 解锁），W3/W4 单独立项不在本批。**〔排期批 4 实施进度的2026-09-28〕**：✅ **4.1 W2/W1 卖出来源已落**（三态开关：`GOT_SELL_SOURCE_ENABLED` 生效默认关 + `GOT_SELL_SOURCE_SHADOW` 影子默认开·跑检测落 `sell_source_shadow` 观测字段不改决策；单测 7 绿，详 §3.1 OPEN-1）；✅ **4.5 zip 金丝雀已落**（`aggregator.py` 家族梯队 `zip(members, member_details)` 长度错配显式留痕，OPEN-4 X1 同型防御）；⏸️ **4.2 P1-1 分位重标 DEFER**（批 2.3 实测 `glue_consumed` 样本仅 **6<10** 交易日，按 gating 顺延至解锁日）**〔2026-10-10 复核：`glue_consumed=true` 已达 11 个归档日（0917/0918/0921/0922/0923/0924/0928/0929/0930/1008/1009），≥10 门槛已过 ⇒ 4.2 可开工；注意它与 OPEN-C1a「glue 样本满 40 交易日」是两个窗，后者仍未满足〕** **〔2026-10-15 负责人拍板：P1-1 现在开工〕**（glue 分位重标，规格按 `archive/agent_glue_plan_0903.md` §P1 P1-1；样本窗自 0917 起算的 `glue_consumed=true` 归档日）**〔2026-10-15 取证完成：15 日窗（0917–1015）实测——两阈值在 glue 语义下无失灵（40 门 3.7% 切面 / 50 门 11% 切面，行为连续）；真绑定约束是过热/拥挤拦截；当日分位数方案因小样本方差建议不改，可选最小修正 50→45 或维持现状；取证报告 `plans/P1-1_glue分位重标取证_20261015.md` + `reports/p1_1_percentile_recalibration_20261015.json`，〕**改不改值归负责人 → **〔2026-10-15 拍板：维持 50 门现状（glue 语义下 45/50 两阈值连续无失灵差异）；当日分位方案因小样本方差同步否决；50→45 可选最小修正仅在下轮触及阈值失灵实证时再议〕**；✅ **4.3 P1-2 护栏复核=验证性无代码**（OVERHEAT/top_n/_wave_coeff 本体不动）；⏳ **4.4 P1-3 `CATALYST_CONFIDENCE_GATE=0.7` 真校准=数值判定归负责人**（§0 性质约束，本批不擅自设值）**〔2026-10-06 取证推进：新脚本 `scripts/calibrate_catalyst_confidence_gate.py` 已入库（只读，不改值），分位读数显示 confidence 无实质区分度（见 §3.4 OPEN-D3）；同时发现 `direction` 语义污染新缺陷→ OPEN-D10，需先修数据再读方向类指标；glue_consumed 仍 9<10 交易日，判读顺延至 10-08 复市后重算〕** |
| **P0-B B3** | `crowded_families` 处置（Node 2 停产 vs 修正口径） | ✅ **已拍板（2026-09-28）：维持现状+加口径标注**，不停产不新增接线。注：旧「无消费者」记载过期——实有 3 处活消费（Node 6 续航 crowded 标记 / Phase 2 追加降权 ×0.90 / 埋伏 G3 输入，2026-09-28 grep 实测）；标注已落（`node2/scoring.py` 产出处 + schemas 两处字段描述；2026-11-16 拆分前位于 `sector_analysis.py`） |

> ⚠️ **批次 5 影子读数有数期作废并重起（2026-09-29 记；2026-10-11 复核更正）**：Ultra Review（`ULTRA_REVIEW_20260928_batch5.md`）发现 Critical #1——`aggregator.run()` 内裸 `os.getenv` 因缺模块级 `import os` 抛 NameError（symtable + 运行时复现双证：断窗内 run() 必崩；域回归 86 passed 未捕获因当时无 run() 级测试）。已补 `import os`（`912cf68`，09-29 14:17 提交）+ 新增 `tests/test_aggregator_run_smoke.py`。**原「0929 之前任何归档的 3b/4b 影子字段均为空/不存在」结论有误（2026-10-11 归档复核推翻）**：0928 归档（21:47:59，meta `git_commit=ae432ab`、`bar_complete=true`、1202.6s）实测已含非空 `conflict_summary_shadow` / `market_theme_shadow` 且 reasoning.md 渲染 🧭——修复当晚已落**工作树**、21:47 全流程 GOT 即冒烟（先跑后提交，与批 4.1 `candidate_pool.json` 23:59:58 同款）；0929 归档 meta 已记 `git_commit=912cf68`。**断窗（合入 `3d71945` 09-28 18:23 → 修复落树）内无归档落入 ⇒ 现存 0928/0929 的 3b/4b 影子读数均为真跑产物、可作标定输入**，读数无需重新累。4.1 `sell_source_shadow` 在 `portfolio_decision`（非 aggregator.run）路径，本就不受影响。

### 5.1 remote 中未被主文档承接的模块

`archive/remote_integration_plan.md` 的 §14.1 A3、§14.2 B4–B8、§7 影子期强制验收指标，在主文档 `agent_glue_plan_0903.md` 的 §11.1 / §11.2 / §11.3 中**无任何落点**：

| 项 | remote 原文 | 主文档状态 |
|---|---|---|
| §14.1 **A3** | 单代理路径不消费记忆（默认 `single` 架构下记忆注入与校准全部休眠） | 未提及 |
| §14.2 **B4–B8** | 仪表盘解析重试 / 双轨 Prompt 维护负担 / 阶段顺序靠 Prompt 约束 / 上下文压缩只覆盖 chat / `stock_scope` 护栏只在 chat 路径 | 未提及（仅 §10.2 模块地图用省略号带过） |
| §7 影子期验收 | 候选池归零率 / near_miss 覆盖率 / `fetch_snapshot_with_fallback` mootdx 前置 | 仅提"重标基线"，三项强制验收标准未逐条承接 |

---

## 6. Phase 6：盘中 0→1 确认闸门

`archive/intraday_gate_plan_0907.md` 状态：**草案（未实施）**。

**硬前置（Phase 6-0 数据地基）**——文档自述"瓶颈不在算法，在数据地基"：

| # | 缺失 | 核查事实 |
|---|---|---|
| F3 | 五档买**量** | `get_realtime_quote` 只取价未取量；通达信 `quotes()` 是否返回 `bid_vol/ask_vol` 列**待核实**（OPEN-I2） |
| F4 | 分时序列 / 分钟 K 线 | 全量检索**无**相关接口 |
| F5 | 集合竞价 | **无接口** |
| W1 | 盘中调度器 | `--got` 日频一次性，无 9:26 / 11:25 / 14:45 定时 |
| W2 | 盘中归档/回放 | `archive` 仅日频 |

文档明示：**不可在地基未验收前开影子期**。

**OPEN-I1…I5**：策略定位边界（打板 vs 低吸）/ 五档量可得性 / 实时性 vs 成本 / 与持仓侧的关系 / Agent 仲裁必要性。

**✅ 已拍板（2026-10-15 负责人：只读取证批）**：仿 TickFlow 能力探测先例，出**一次性只读探测脚本**定四接口可行性——① 五档买量（`quotes()` 是否含 `bid_vol/ask_vol`，OPEN-I2）/ ② 分时序列·分钟 K（现全量检索无接口）/ ③ 集合竞价（现无接口）/ ④ 盘中调度（`--got` 日频一次性，9:26/11:25/14:45 定时能力）。产出=可行性结论 + OPEN-I1…I5 逐项更新，**不开影子期、不排实施**（文档明示：地基未验收前不可开影子期）**〔2026-10-15 已实施：`scripts/probe_intraday_capabilities.py` 真实跑通（mootdx TCP 主站 117.34.114.15:7709），结论 [`plans/Phase6-0_盘中数据地基探测_20261015.md`](plans/Phase6-0_%E7%9B%98%E4%B8%AD%E6%95%B0%E6%8D%AE%E5%9C%B0%E5%9F%BA%E6%8E%A2%E6%B5%8B_20261015.md)——**F3 五档买量可用**（`quotes()` 46 列含 bid1~5/bid_vol1~5/ask_vol1~5，沪深双样本有值，OPEN-I2 解决）；**F4 分时/分钟K 可用**（`minute()` 240 行三列 + `bars(frequency=8)` 1 分钟 K 13 列，OPEN-I3 解决）；**F5 集合竞价部分可用**（`transactions()` 历史逐笔 50 行五列可得，9:15-9:25 段待交易日补测，OPEN-I4 部分解决）；**W1 调度可行**（Windows 任务计划程序 schtasks 零依赖 或 schedule 库常驻进程）；OPEN-I1 策略定位边界仍待裁决。地基四接口验收后可议 Phase 6-1 影子期（开不开归负责人）〕**。 **〔2026-10-15 拍板：批准开 Phase 6-1 影子期〕**——F3 五档/F4 分钟K 已实证可用，地基验收达成；F5 集合竞价 9:15-9:25 段待交易日补测后再定其子项；影子开关与判据随实施稿出 **〔2026-10-15 实施稿已出：[`plans/Phase6-1_盘中闸门影子期实施稿_20261015.md`](plans/Phase6-1_%E7%9B%98%E4%B8%AD%E9%97%B8%E9%97%A8%E5%BD%B1%E5%AD%90%E6%9C%9F%E5%AE%9E%E6%96%BD%E7%A8%BF_20261015.md)——三开关 `INTRADAY_GATE_ENABLED`（缺省 false）/`INTRADAY_GATE_SHADOW`（缺省 true）/`INTRADAY_GATE_TOPN`（缺省 8）+ 三时点规则判据 + I1-I6 计数口径（影子期仅计跑满三时点交易日）+ 落码清单 10 项（含 `UnifiedRealtimeQuote` 五档量上浮 / `get_minute_data` 新增 / `--got-intraday` 子命令）；待负责人批准后落码〕**。

---

## 7. 需裁决事项

> 📄 **2026-09-26 决策简报**：本表中的硬裁决项（#1/#3/#4/#5/#6 + C-P13/OPEN-C1 重标）已逐项给出选项/影响面/实测证据/建议，详见 [`decision_brief_20260926.md`](archive/decision_brief_20260926.md)。
> ✅ **2026-09-26 已拍板并实施（同日第二批）**：#1a / #3a / #4b / #5a / #6a / C-P13a / OPEN-C1a，逐项结果见下表「已拍板」标注与简报「拍板结果」节。

| # | 项 | 性质 |
|---|---|---|
| 1 | `sector_role_map` 的 fallback 是 `"mainline"`（**放大风险**而非保守侧） | ✅ **已拍板 #1a（2026-09-26）：保持 `"mainline"` 不变**。理由：实测归档侧显式未命中样本 = 0，修一个疑似无害的分支只有理论收益，且改取值会使全部历史回放基线漂移。注：「板块名非空但查不到→mainline 1.0×」与「验证清空→unknown 0.55×」两处口径不一致为**已知并被接受**，再翻案需新证据 |
| 2 | ~~`GlueStrength.basis` 无生产者~~ ✅ **已结**（`basis` 是常量口径声明，语义落在 prompt `aggregator.py:824`，见 §1.C C-P9）；**仅剩** `HotStock.mention_source` 的 `nga_mention` 值无生产者（实测只有 `sentiment_analysis.py:805` eastmoney / `:836` xueqiu 两个生产者）。**【2026-09-26 半结】**注释层已落：`schemas.py:544` 声明 `nga_mention` 为预留值、当前无生产者。**【已拍板 #2a（2026-09-28）：不接线、维持预留】**——A6 退役后 NGAS 源不在链路，接无源枚举=死代码（属 §9 缺陷谱系）；注释已同日更新标拍板，本项**结项** | ✅ **已拍板 #2a，结项（2026-09-28）** |
| 3 | `signal_dates` 的口径：「**按次**」还是「**按日**」 | ✅ **已拍板 #3a 并实施（2026-09-26）：按日去重**——`persistence.py` 每种信号类型每日最多记 1 条，`signal_count_30d` 语义由「30 日次数」变为「30 日天数」（逐板块明细仍在 unified.json cross_node_signals 可取证）；单测 2 例（同日多板块共振 / 同日重跑幂等）。存量历史条目不改写，随 30 日窗口自然衰减；R5 复测仍按原计划 10-11 后跑 `verify_same_day_idempotency.py` 确认归零（详见 §9 #5） |
| 4 | 存量的 **4 份测试污染归档产物**是否清理（`data/got_daily/20260911/agent_glue.json`、`20260912/agent_glue.json` 及各自 `_replay/` 一份） | ✅ **已拍板 #4b 并执行（2026-09-26）：备份后删除**——4 份已移入 `data/got_daily_backup_20260926_1700/`（留档清单含 md5 与 verification.md §2.2/§4.1 互证），原目录仅剩空 `_replay/` 子目录（盘点按文件存在性判定，无影响）；现场证据以备份 + verification.md 文字记载形式保留 |
| 5 | **R-B8 的 `market_regime.*` 字段去留**（2026-09-14 干跑发现） | ✅ **已拍板 #5a 并实施（2026-09-26）：移出「应不变」清单**——`verify_layer_b_consistency.py` 的 `_collect_state_fields` 不再提取 regime/dwell_days/previous_regime/transition_count/transition_pending 五字段；`check_r_b8_r_b9` 对该子集单独比对并在证据行列「按设计 SKIP，不计 FAIL」；零生产代码改动，verification.md §4/§5.1 同步 |
| 6 | **R-B8 / R-B9 / R-C7 在现工器下是否继续推进** | ✅ **已拍板 #6a（2026-09-26）：维持「仅归档」边界，不扩 `--got-replay` 链路**——§1.F.b 已自愈后主要痛点解除，扩链路成本/风险与收益不对等；§1.F.a 继续按设计文档记录限制。**【2026-10-14 落笔结案】R-B3 / R-B8 / R-B9 依本裁决直接结案（工器不覆 Node 2 属设计边界、非回归），R-C7 另由 `TestC3ShadowPeriodEquivalence`（C3）行为面单测替代结案**——具体行内容见 [`verification.md`](verification.md) §4/§5 表 | 
| 7 | **regime 状态机切换计数器停摆根因分析**（2026-09-26 新增并经归档实测定根因，自 A6 阶段 2 条件 3 移出时登记）：见下方「§7.1 停摆根因实测」 | ✅ **已实施**（2026-09-26）：迟滞豁免（`pinned_days≥3`）解确认死锁 + `transition_events` 事件列表修正 `transition_count` 语义 + 应急回退开关 `DISABLE_REGIME_OSCILLATION_FIX`，详见 §7.1 实施记录 |
| 8 | **P2-1 `affected_sectors` 是否升级 `list[dict]`（区分正负面）**（2026-09-26 收口时登记）：原预期随 T5 对齐层退役消失，接线后重判该层保留、字段活消费，「待退役」归属作废（见 §2 表） | ✅ **已拍板 #8a（2026-09-28）：不升级，明示「不区分正负面」为长期口径**。理由：需同步改 3 处且漂移历史回放基线，当前无「负面被当正面加分」的实证病例。口径声明已落三处（schemas 字段描述 / `_group_events_by_sector` / `_align_events_to_sectors`），翻案需新证据并同步改这三处 |
| 9 | **解禁事件的度量层次与用途**——是板块级负向退出证据，还是个股级中性提示？（2026-10-06 由【架构计划】WI-P2-4 取证引出，§11.6 → §11.9） | ✅ **已拍板（2026-10-06 负责人裁决）：个股级 · 中性 · 纯展示**。裁决原话「解禁是个股层级的事件，最多也就是个中性事件；分析解禁也只用分析持仓和每日的推荐票的解禁信息」。结果：① **不建 risk_events 通道、不引入 `GOT_RISK_EVENTS`**，改为持仓 code ∪ 当日推荐 code 的个股级解禁查询，只在报告作一行提示，**不进 `catalyst_events`、不参与评分/排序/退出**；② §11.6 的板块级反指读数（解禁板块 T+5 超额 +0.99%，p=0.00016）**改标为「不适用」而非「前提被证伪」**——板块级跑赢不能否定「解禁股自身走弱」，那个命题在板块口径下从未被检验；③ 范围收窄到只做解禁（减持/业绩预亏另议），前瞻窗口天数与占比提示阈值待实现时拍。**⚠️ 编号冲突**：本表 #9 说的是【架构计划】**WI-P2-4**，与 §2 处置表的「P2-4」（0902 审计的「其他」家族垃圾箱）**同号不同物** |
| 10 | **减持 / 业绩预亏的定性与数据源**（2026-10-06 由【架构计划】WI-P2-4 的「范围只做解禁」引出，负责人定性「这俩是负面性事件」；详见【架构计划】§11.10） | ✅ **已拍板（2026-10-06 三项裁决）**：① 预亏反向 bug＝**先取证再分流**——取证已跑完（`scripts/audit_earnings_forecast_direction.py`，产物 `data/earnings_forecast_evidence.json`）：**价格面检不出任何一个「预告类型」显著跑输基准**（负面合并组 T+5 超额 +0.66%、p=0.143、n=187；Wilson95 [0.375, 0.516] 跨 0.5），所以 `negative` 只能按**语义标签**打并明写「未经价格标定」，WI 落新增 **WI-P1-10**；② 减持源＝**暂用 LLM 新闻通路**——但要更正一条我给错的依据：akshare 1.18.91 **并非无减持接口**，`stock_ggcg_em(symbol="股东减持")`（实测 113,021 行 / 111 s，无日期参数）与 `stock_hold_management_detail_cninfo(symbol="减持")`（16,581 行 / 3.3 s，仅董监高）都在；真正的缺口是**没有前瞻的「减持计划/拟减持」公告源**（全库两词零命中）⇒ 裁决仍成立但理由换成这条，回溯性变动源可供新增 **WI-P2-13**（预亏/减持/解禁三行个股级提示进 `portfolio_decision.warnings`，零决策影响）使用；③ 决策参与度＝**先停在「停止污染」**，不新建个股级减分/否决通路。**〔⚠️ 2026-10-10 补注（防按死改动面开工）**：WI-P1-10 原实现面（`catalyst_calendar._fetch_earnings_calendar` / `_build_structured_events`）已随 **verification.md 2026-10-08 裁决退役**（个股级财报整体撤出催化剂日历，9 函数 −332 行，验收判据钉死 `source.startswith('akshare_')` 计数=0）⇒ 残余 scope＝bundle→RiskAgent 侧消费 `earnings.forecast_type`（P1-11 已取到字段，`data_provider/fundamental_adapter.py:493-495` 唯一生产者，src/ 现零消费者），**开工前须先改写 WI**，详见【架构计划】§200 状态头；按原文实施＝复活已裁决退役的通道。**〕⚠️ **附带发现的活 bug 待拍**：`data_provider/fundamental_adapter.py:343-348` 用 `stock_yjyg_em(symbol=code)`，而实测该接口只收 `date` → TypeError 落第二候选 `{}` → 拿 **2020-03-31 报告期**的预告（陈旧 6 年）再按 code 过滤 ⇒ `earnings.forecast_summary` 要么空要么陈旧；`stock_yjbb_em`（默认 20200331）/`stock_yjkb_em`（默认 20211231）同病，消费者含 **RiskAgent 的 get_stock_info 工具**（`agent/tools/data_tools.py:460`）——单股分析体系的「业绩预亏」否决通路长期喂空/陈旧字段，**比催化剂日历那条更活**。⇒ **已拍板（2026-10-06 负责人：「立即另开 WI 修」）并已落地为【架构计划】WI-P1-11 / §11.11**：实测危害比本段估的更大——不止一个字段空，而是整个 `get_fundamental_bundle` 8.83 s / 6.47 s 超了 3.0 s 预算被丢弃（growth/earnings/institution 全块长期失效）；修后改为按报告期取全市场表 + 进程内缓存，后续股票 2.4~3.0 s，并新增 `earnings.forecast_type`（预增/首亏/扭亏…——WI-P1-10 与 WI-P2-13 真正需要的输入）。**仍待拍的两件**：① `fundamental_fetch_timeout_seconds=3.0` 与逐源延迟不匹配（**修后首股仍 9.8 s 超时**）——已另登本表 **#11**（已拍「先挂 backlog 观察」）；② 同族未修项（`stock_institute_hold` 默认 20051 陈旧表 / `stock_gdfx_top_10_em` 实测 KeyError / `stock_individual_fund_flow({"symbol"})` 死候选）均需先定口径 |
| 11 | **基本面 bundle 时间预算与逐源延迟不匹配**（2026-10-06 由【架构计划】WI-P1-11 修后遗留引出，§11.11 遗留 (a)）：`fundamental_fetch_timeout_seconds=3.0`（`src/config.py:985`）是给**整个 bundle** 的（`base.py:3079-3085`），而 akshare 业绩类接口是「按报告期返回全市场表」——**一个报告期只拉一次**，所以同日逐只股票里**只有首股付这份钱**（实测修后首股 9.84 s、后续 2.4~3.0 s）⇒ 首只股票的基本面上下文仍会被 `_run_with_timeout` 丢弃 | ⏸ **已拍板（2026-10-06 负责人：「先挂 backlog 观察」）**：不动任何配置、不另开 WI，先在真实逐日跑里统计 bundle 延迟分位与 `earnings`/`growth`/`institution` 各块的**实际超时率**，有读数再决定是提预算还是把基本面取数从 3 s 主链路挪出。**理由**：拿一只样本股（600187，首股付表拉取）的读数去调全局超时是错的；提预算的代价是基本面不可用时拖慢整轮并挤占共享 stage 预算，且属全局性能参数、动它需回放基线对账。**已知限制（须随本条一并读）**：单只股票的一次性分析路径（`services/alphasift_service.py:2162`、`agent/tools/data_tools.py:460` 的 RiskAgent get_stock_info）不存在「后续股票摊薄」——它就是首股，**可能长期拿不到基本面**；观察期统计需把逐日批量路径与单股一次性路径**分开计**，混在一起会把单股路径的超时率摊平掉。**〔审核订正 2026-10-07，【架构计划】§11.11 审核订正段〕**：①「只拉一次」严格说是「**非空表**只拉一次」——失败/空表不写缓存，未公布报告期（如 10 月初的 20260930）会被逐股重复拉取（O(股数) 次失败请求），观察期统计 bundle 延迟时需覆盖这份钱，负缓存（30~60 s 短 TTL）待实施随本条一并拍；② adapter 单例 + 锁外拉取，8 并发下首批股票惊群重复拉全市场表（瞬时 IO/延迟尖峰，非正确性 bug），本轮登记不修，随观察期一并看 |
| 12 | **WI-P1-7(b) 家族兜底阈值重标定与 enabled 转正**（2026-10-06 由 shadow 首批读数引出，【架构计划】§11.13）：`GOT_FAMILY_EMBED_MIN_SCORE=0.55` / `MIN_MARGIN=0.05` 实测在真实数据上**不可达**（10 归档日 93 个「其他」板块 93/93 全 `low_score` 被拒，score 最高仅 0.5143）——照现值转正 enabled 是彻底空转 | ✅ **已拍板（2026-10-06 负责人：「另开阈值重标定 WI」）→ ✅ **排期实施确认（2026-10-15 负责人拍板：排期）**：WI 四项不变——① 扩样本复跑（归档共 49 日；「其他」存量随词表演进塌缩，取样权衡代表性）；② 在 0.45~0.50 区间定 S/M；③ **盲区候选集裁决**：`FALLBACK_FAMILIES`（14）vs `PROMPT_EXPOSED_FAMILIES`（12）对齐；④ 达标后才谈 enabled。**10-15 复核锚点**：现值 `GOT_FAMILY_EMBED_MIN_SCORE=0.55`/`MIN_MARGIN=0.05` 实测 93/93 全拒（score 最高 0.5143）——照现值转正即空转，重标定不改则兜底通道持续零产出 **〔2026-10-15 WI 代码侧实施：① 打分结构修正=两-term `cos×0.6+keyword_overlap×0.4`（`GOT_FAMILY_SCORING_V2` 开关默认关，默认关=旧逻辑逐字节不变）+ ② 语义兜底 bypass（关键词覆盖率≥0.8 直接归家族，trace `fallback_reason='keyword_exact'`）+ ④ 网格复跑管线就绪（`scripts/calibrate_family_threshold.py` 扫 761 个真实「其他」板块、S×M 网格跑通）——**⚠️ S=0.48/M=0.03 系伪 cosine（hash 模拟）占位数，非标定结论**：归档不含历史 cosine 分数（family_embed 历史默认 off），真实标定须先开 shadow（V2=1 + fallback=shadow）积累 ≥5 交易日真实 cosine 读数后复跑脚本；M 区间与通过率推荐在真实数据下全部重验。**超范围项由负责人确认去留**：③ 新增 3 个 env 键（SCORING_V2/KEYWORD_WEIGHT/KEYWORD_EXACT_BYPASS，均默认关/稳态）为 WI 四项之外的结构性新增；盲区候选集对齐（WI②）已出报告 [`plans/家族兜底盲区候选集对齐_20261015.md`](plans/%E5%AE%B6%E6%97%8F%E5%85%9C%E5%BA%95%E7%9B%B2%E5%8C%BA%E5%80%99%E9%80%89%E9%9B%86%E5%AF%B9%E9%BD%90_20261015.md)（差集={华为生态,前沿科技}，推荐 FALLBACK 收缩到 PROMPT 12 个，零在线行为变更，待拍板）。取证报告 [`plans/家族兜底阈值重标WI_20261015.md`](plans/%E5%AE%B6%E6%97%8F%E5%85%9C%E5%BA%95%E9%98%88%E5%80%BC%E9%87%8D%E6%A0%87WI_20261015.md)〕 **〔2026-10-15 拍板：3 个新 env 键保留（全默认关零风险）+ 盲区候选选拍 A（FALLBACK 收缩到 PROMPT 12 个）〕**——注：`family_keywords.py:145` 「刻意不告知 LLM」注释为选项 A 反证，实施收缩时须先与负责人确认该注释语义是否已被本拍板覆盖 |
| 13 | **F-1 候选池快照废数据的修法口径**（2026-10-11 审查挂号，见 §1.A 表尾）：`_save_candidate_pool_snapshot._row()` 按对象属性取值，但生产 universe 是 `List[Dict]` ⇒ 快照恒空。两个候选修法：① `_row()` 双口径兼容（dict 用 `s.get(...)`、对象用 `getattr`）——改动最小但把类型二义性固化进函数；② `_extract_got_universe` 统一返回对象（或快照入口先转换）——口径单一但改动面大、需回归 GOT 模式选股全链 | ✅ **已拍板并实施（2026-10-14 负责人选「dict 直修·窄契约」）：`_row()` 全改 dict 键口径 `s.get(...)`（板块键钉死 `s.get("sector")`——dict 行没有 sector_name 键），finalist_codes 保持 getattr（finalists 生产形态本就是 `List[ScreenerStock]`）；**不写对象兜底分支**（唯一对象调用方是错误单测本身），docstring 钉死输入契约（不采纳①双口径——固化类型二义性；不采纳②统一转对象——改动面大需回归选股全链）。单测同步改为生产双形态（dict universe + ScreenerStock finalists）+ 非 finalist 行 `is_finalist=false` 断言。failing-before/passing-after 闭环：旧 `_row` 对 dict 逐字段复现归档废行；修复后 `tests/test_family_top...` 56 passed。**消费方更正（2026-10-14 复核）**：快照当前**零消费方**——`scripts/fxg_pair_report.py` 只读 `fxg_baseline_scoring.json` + `portfolio_decision.json`，不 load candidate_pool.json（`CHANGELOG.md` 「对照脚本扫三份产物」表述与代码不符，属 §8 #15 文档说谎谱系；**已订正（2026-10-14，CHANGELOG:50 就地改写为两份产物）**）；S-4「离线复算补位来源」设计意图未落地，属预留观测件。**废档面**：1009(1行)/1010(1)/1012(53)/1013(1)/1014(24) 五份归档全空（1012 起每日 +1 份；20261012 的 61 行系 10-12 修订行当日 10:06 实跑读数，现盘 53 行系同日重跑覆盖归档，两读数都真），10-14 为最后污染日 | ⏳ → ✅（2026-10-14）|
| 14 | **regime 钉死的新形态：transition 夹层交替绕过 §7.1 迟滞豁免**（2026-10-11 审查挂号，增量证据见 §7.1 尾「2026-10-11 增量」块）：dwell 已累至 17，豁免仍永不触发。候选方向：① 豁免判定改用 `dwell_days`（输出连续钉住天数）而非 `pinned_days`（情形 3 连击数）——dwell=17 已远超任何合理确认窗，改键即可打破；② 情形 1 清 pending 时保留 pinned 累计；③ 是否把 transition 视为可确认目标值（语义层重定义）。**影响面**：钉死的是 Node 6 输出 `unified.market_regime.regime`；bear 收手闸门**不受影响**（`portfolio_decision.py:4118-4125` 明文只认 Node 1 自产 `market_state.regime`，1009 实测 Node1=bear、闸门正常触发条件成立）——真实下游影响是 `regime_scale`/`market_regime` 派生量与依赖 Node 6 输出的展示/复盘口径 | ✅ **已拍板（2026-10-15 负责人选 ④ jump penalty λ）**：文献对照分析稿推荐序 ④→退①→②否决获采纳——**结构性删除确认层**，`s_t = argmin_s[|regime_score−θ_s| + λ·1{s≠s_{t-1}}]`，θ_bull/θ_bear 用现有 EMA 基线（α=0.3）冷启动标定，λ 网格 {0.3,0.5,1.0,2.0}×σ 回放 0910–1009 振荡窗标定（若振荡窗 switch>20/窗加密至 8 值网格）；情形 1/3、pinned_days、迟滞豁免整层退役，`dwell_days` 保留为纯观测字段；回滚键语义改挂 `GOT_REGIME_JUMP_PENALTY`。**实施纪律（影子先行）**：先 λ 标定回放（`--got-replay`，0910–1009 窗）→ 影子 5 个交易日再切生产，**不动历史归档**（历史 regime 口径漂移仅影响回放对账，归档原文不改）；bear 收手闸门读 Node 1 raw（`portfolio_decision.py:4118-4125`）不受本修法影响。另：10-15 实测 raw 自 0928 起连续 9 日 bear 而 confirmed 拖至 1015 才切换——确认层把 bear 信号压 8 个交易日，滞后期间 `final_position_limit` 按 transition 档 0.6 跑（bear-established 0.5，上限偏松 20%）且 `transition_count` 衰减期 ×0.8 惩罚与 range_reversal 全程熄灭，此为本修法的实证动机，λ 标定回放须复现该窗口对照。**✅ 已实施（2026-10-15 影子先行落地）**：两级开关 `GOT_REGIME_JUMP_SHADOW`（缺省 1，影子层落 `shadow_regime_jump.json`，replay 跳过）+ `GOT_REGIME_JUMP_PENALTY`（缺省 0，=1 才替换状态机）；`REGIME_JUMP_LAMBDA` 缺省 0.25（env 可覆盖；θ 固定 ±0.3 不设开关，EMA 标定留待影子读数后复核）；`MarketRegime.raw_regime_score` 新字段（4 位小数，不参与决策、不进 R-B8 幂等组）；call site 四分支（replay/DISABLE 跳过 → PENALTY=1 jump 生产 → else 原状态机 + 影子旁路 try/except）。λ 标定走独立离线脚本 `scripts/calibrate_regime_jump_penalty.py`（非 replay 接线）：45 日全窗 20260805–20261015、标定窗 0910–1009 共 15 日 σ=0.4929，六档——无记忆基线窗 10/全窗 31；0.15→7/8/24；0.25→7/8/23；0.3→6/7/17；0.5→4/7/9；1.0/2.0→0/钉死⚠。影子判据（5 交易日，clock_start=2026-10-16）已登 `docs/got/verification.md`「补登 #2」：① agree≥80% ② 方向一致不低于无记忆基线 ③ switch≤现行状态机 ④ 零决策红线；`.env.example` 同步登记；archive.py 渲染块+转正进度行+`archive_daily_run` ② 搬运分支（防原子替换删当日影子产物）；`tests/test_node6_regime_state.py::TestRegimeJumpModel` 7 例，conda + .venv 双 31 passed **〔2026-10-15 拍板：REGIME_JUMP_LAMBDA 维持 0.25 缺省〕**——0.25=0.5σ 纪律缺省；λ≥1.0 钉死锚点态作废；影子读数（clock_start=10-16）若触发再复核 |
| 15 | **`industry_top` 行业视角如何进决策面（待分析）**（2026-10-14 由 §1.J 一裁「待分析实施」挂号）：两套宇宙（881xxx 行业 / 880xxx 概念）从不相遇，接线须先回答「行业风格到底驱动什么」。候选落点见 [`regime与数据流断路_文献对照分析_20261011.md`](plans/regime与数据流断路_文献对照分析_20261011.md) 分析二（Node 6 续航检查：`active_mainline` 与 `industry_top` 重叠率交叉验证）。⚠️ 分析必须先处理两个实测约束：① 该宇宙 `state` 恒 `neutral`、`tier` 恒空（无生命周期语义可直接喂下游；2026-11-16 v2 起 `state` 列已停写，行业行仍是 `lane_hint=neutral` 且无 lifecycle）；② GATE-2 `scripts/calibrate_optimal_stop.py:116` 已把它列入扫表名单但被主线判据过滤（§1.J 一行的订正注） | ⏳ **待分析（2026-10-14）** → ✅ **已批准出分析稿（2026-10-15 负责人拍板）**：不直接接线，先出分析稿再定 WI；落点=Node 6 续航检查 `active_mainline` ∩ `industry_top` 重叠率交叉验证（分析二口径）；分析稿须先处理两实测约束——① 881xxx 宇宙 `state` 恒 `neutral`、`tier` 恒空；② GATE-2 `scripts/calibrate_optimal_stop.py:116` 名义被扫、实质被主线判据过滤零贡献。删除已被负责人排除。**〔2026-10-15 分析稿已出：plans/industry_top行业视角分析稿_20261015.md——重叠率仅 6-13% 信号稀缺但可作交叉验证（阈值建议 ≥20%），state/tier 恒值约束下仅 score/indicators 可用，GATE-2 零贡献建议从 sector_lists 移除，接线 WI 归负责人裁决〕**
| 16 | **`cross_node_signals` 决策面接入 + `decision_path_hint`→T3（待分析）**（2026-10-14 由 §1.J 四裁「待分析实施」挂号）：分析须覆盖三点 —— ① 4 类信号各自的**目标决策阶段**路由（按 Semantic Consensus 原则路由到拥有该风险的阶段，不做通用共识层加权）；② 与 §7 #14 的**串联前置**（`bull_confirmation` 的门读被钉死的 Node 6 regime，#14 未拍板前该类不可能有样本）；③ `decision_path_hint` 只作「冲突类别 + 建议关注路径」的路由提示、**不得当 T3 的额外投票或权重**，影子 A/B 设计沿用 [`regime与数据流断路_文献对照分析_20261011.md`](plans/regime与数据流断路_文献对照分析_20261011.md) 分析二口径（新开关 `GOT_T3_HINT_SHADOW`、回放双跑落 `shadow_t3_hint.json`、≥10 归档日才评估）。**2026-10-15 裁决落点（[裁决分析稿](plans/GOT三问架构裁决_20261014.md) §4/§7）**：三路并列（T3 verdict / cross_node_signals / 3b veto_buy——3b veto 已接线默认影子，见 §5 Phase 3b 行）统一进**决策编排层**，路由按本行 ① 各信号路由到拥有该风险的决策阶段；`bull_confirmation` 与 #14 串联前置保持，#14 拍板前该类信号只落 trace 标 `blocked_by_regime_pin`、不产生路由行为 | ⏳ **待分析（2026-10-14）** → ✅ **已拍板（2026-10-15 负责人：等 E1 攒读数）**：hint A/B 暂不推进，避免与 T3 路由影子（E1，10-15 起读数）互相污染；待 E1 归一化口径（A 案：关键词映射+抽样复核）跑通并积累样本后再定 hint A/B 排期。串联前置保持：`bull_confirmation` 依赖 #14 regime 修复后才可能有有效样本 |
| 17 | **埋伏 per-lane validation（通道内交叉验证，待分析）**（2026-10-15 由三问裁决 Q3 挂号）：拆分后的埋伏板块不适配现 Node 6 仲裁（对称多源仲裁对左侧吸筹票是错尺），改为 `_build_ambush_channel`（aggregator.py:2600）通道内交叉验证三条 —— G1-G4 闸门冲突互查 / 催化 vs 价格位置（追高否决）/ 事件取消 vs 池内天数。**纯影子先行（≥10 交易日）**，零决策改动；实施挂[实施计划](plans/GOT三问架构裁决_实施计划_20261015.md) Phase F（详细规则集 F1-F3） | ⏳ **待分析（2026-10-15）**：Phase F 规则集随实施稿出；闸门源码锚点见裁决稿 §5（`_build_ambush_channel`，aggregator.py:2600）。**〔2026-11-02 注记：F1 三规则已影子落码（`aggregator._build_ambush_channel` 旁挂 `ambush_lane_validation`），本条剩余为规则集判读/转正，不是未落码〕** |
| 18 | **问财「军贸概念」成分跨查询漂移 → 池级蹭概念漏网**（2026-10-21 挂号）：2026-10-20 实测两连击——① 同日两次同文案查询返回**两组完全不同的 30 只**（探针 A 含 920641/688004；探针 B 复现生产条款含 001239/002164/600178），THS mobile 语义检索无确定性；② 两组均不含 601778 晶科科技（TDX/东财归属光伏/绿电 31 板块，零军工），但生产 universe 15 只「军贸主线」含 601778/浙江新能/江苏新能/芯能科技等绿电票 ⇒ 生产条款示例命中了漂移应答。**已验证非本仓缺陷**：`resolver.resolve_with_kind("军贸概念")` 恒等返回（别名表未改写）；880914 为 TDX 板块、Node 2 侧板块评分（78 分）与此无关。**新裁判（板块验证）当轮兜住了**（601778 insufficient_evidence 清标签），但①漏洞在验证上游——池级漏斗 R2-R5 消耗算力打分蹭概念票、R0-R5 轮次统计被污染；②验证是逐票判定，无法回收整段漂移应答。候选修法：成分列表与生产条款示例做**稳定性双查**（同 query 两次交集过滤）/ 军贸概念补 `concept_industry_map` 行业过滤词（军工/国防/船舶——现 map 无该板块，行业过滤被跳过）/ 入池后用 `get_belong_boards` 做 TDX 概念反查软校验 | ✅ **已实施（2026-10-21 用户裁决选②行业过滤词，最窄零新依赖）**：`stock_screener.py` `concept_industry_map` 补 `"军贸概念": ["军工","国防","航空","航天","兵器","船舶","雷达","导弹"]`（`# ── 军工/航天 ──` 段尾），`_try_query` 内既有过滤循环由 no-op 转为生效 → 601778/浙江新能等绿电/消费漂移票在入池前被剔，江龙船艇/北方导航/中国海防等军工行业票保留；过滤后为空由既有「返回量不足」第 1.5 轮放松 + 第 2 轮降级接管（fail-closed 可接受）。契约锁 `tests/test_junmao_industry_filter.py`（打桩问财返回 5 只混合行业，断言绿电两票被剔）。① 稳定性双查、③ `get_belong_boards` 反查**未采纳**（前者双倍问财配额且仍无确定性，后者引入新依赖） |
| 19 | **板块校验比对对象错位 + 三张别名表互不相通**（2026-10-21 由 verification.md 阻塞项③转入）：校验比的是 Node 6 标签（`universe[].sector`）而非**问财实际查询板块**；`data/wencai_board_aliases.json` 已记 `液冷服务→液冷服务器`（source=auto, verified=2026-10-20）、`数据中心→数据中心(AIDC)`，但校验走 `src/got/board_aliases.normalize_sector_name`（无桥接）→ 001400/002076 被误拦（29 只成员实为 AI 服务器供应链：飞荣达/同飞股份/苏州天脉/立讯精密/蓝思科技/润建股份…，**不该拦**）；军贸侧 601778 属问财污染（**该拦**），与本条不同源。后果：埋伏道 0 只 `buy_dip` → D3 分道预算数值路径生产 **0 次执行**，验收口径阻塞（verification.md 阻塞项）。候选修法：① `resolve_with_kind` 产物随 universe 透传作为校验标签（最窄、不动信任边界）② 三表桥接 ③ GOT 信任模式（等同撤回 09-22 审核 3.3） | ✅ **已实施（2026-10-21 用户裁决选①透传，最窄不动信任边界）**：问财实际查询名（`resolve_with_kind`/别名改写/自愈产物）随成分股 dict 带 `sector_query_board` → universe 行 → `ScreenerStock.sector_query_board`（三处构造：主线轮次 5 / 埋伏道主路径 / fail-open）；Node 7 `_verify_candidate_sectors` 检索模板与 `boards` 候选首位改用 `verify_board = sector_query_board or tagged_sector`（空串=旧行为逐字节一致），**Node 6 标签仍写入 `sector_intel_map` 键/FXG 剔除/family 归因与归档**（`_sector_verify_evidence[].sector` 仍记标签）。`candidate_pool.json` universe 行补 `sector_query_board` 供 D1 事后核对差异样本。契约锁 `tests/test_verify_candidate_sectors.py` 2 例 + `tests/test_junmao_industry_filter.py` 写回 1 例；端到端冒烟 001400 实名检索 `available=True`。② 三表桥接、③ GOT 信任模式**未采纳** |
| 20 | **催化剂价值分级 #1：全局事件身份重锚 + macro_rule 退出评分池**（2026-10-21 挂号，同日实施）：`catalyst_identities` 身份表以 `global_event` 为单位锁定首次 catalyst_date，按**陈旧度**判重锚（`news_date - first_anchor_date < CATALYST_WINDOW_DAYS=14` 日历日不重锚；根治「同一 SK 海力士事件 19 行」的日期进 ID 永生问题，Tetlock 2011 陈旧新闻证据）；`CATALYST_MACRO_AS_REGIME_REF=true` 把 PMI/CPI/社融/LPR 从聚合/选股/Phase2 三个评分入口排除（macro 实测方向正确率 1/10 + Savor-Wilson 2013 公告溢价=事件日属性），事件仍入日历与归档。重锚窗口取值（7/14/30 日）与 conf 闸重标定等待 `reports/catalyst_value_tier_20261021.md` 取证后拍板 | ✅ **已实施（2026-10-21，用户裁决跳过影子纪律，直接生效；回滚键 `GOT_CATALYST_MACRO_AS_REGIME_REF=false`）**：判据见 verification.md 2026-10-21 节 |
| 21 | **Node 4 全量标题 LLM 初筛 + global_map 事件目录治理**（2026-10-22 挂号，同日实施）：① 旧口径按 `_calculate_weight` 排序取前 50 条喂 LLM（10-20 实测 364 条原始新闻 → LLM 只看 ≤50 条，《DeepSeek开源推理框架DeepInfer…》从未进 `node4_events`，10-21 日历完全没有它）；weight 的「热度」项度量媒体热度而非对 A 股的影响深度（实测个股涨停播报 22.4 压过产业级开源/全球气候异常 11.6 达 1.9 倍），已删除，事件价值判定交给 LLM 全量初筛（同 Node 6 A6 阶段 2「规则价值判断不可靠」教训）；② `GLOBAL_TO_A_SHARE_MAP` 是固定事件目录，10-21 日历里 SK 海力士事件的 `source_news` 是《三星8纳米…》工艺新闻（顶了财报名头）——13 条全补 `event_type_fixed`/`review_note`，日期确定型（earnings/policy/data/macro）缺 `anchor_keywords` 时 fail-closed；一次性大事件走单列通道 `src/got/global_events_manual.py` | ✅ **已实施（2026-10-22）**：两段式（阶段 1 全量标题无上限初筛 ≤12 条 → 阶段 2 细读抽事件）+ 昨日漏读补读（近 3 日未吸收标题全量去重后回灌，前缀 `[昨日]`；真库实测证明原定的 `appearance_count` 前 20 条被热榜噪声占满且漏掉 DeepInfer，故删除热度排序与预截断）+ weight 三项化（来源 40%/时效 35%/多源 25%）+ global_map 治理与单列通道。回滚：`GOT_NEWS_TITLE_SHORTLIST_ENABLED=false`（回 weight 前 50 条旧路径）/`GOT_NEWS_TITLE_SHORTLIST_SIZE`/`GOT_NEWS_CARRY_PREV_TITLES=false`；map 侧无开关（补锚定词即恢复被 fail-closed 的映射）。判据与实测见 [`verification.md`](verification.md) 2026-10-22 节 |
| 22 | **CLS 电报分页不前进，`limit` 深度是假的**（2026-10-27 新闻快照采集时实测发现，零代码改动）：`fetch_cls_telegraph(limit)` 以 `last_time = roll[-1]["ctime"]` 翻页（`src/got/news_feeds.py:309`），但 endpoint 忽略该参数——`limit=20/60/200` 返回 20/60/200 行，**唯一标题仅 20/20/21 条**，时间跨度同为约 35–40 分钟。Node 4 `limit=120`（6 页）后 5 页是同一批最新电报重复，白耗 5 个签名请求；窗口深度无法靠加大 `limit` 延长，CLS 真实可得窗口恒为「最新约 20 条」，docstring「覆盖约 1–3 小时」与实测不符。影响：① 小时快照仍漏 CLS 峰值约 20 分钟/小时；② 约 5/6 请求浪费在重复页 | **挂起待查**：先确认是否存在正确的分页游标参数或其它 CLS 入口，再决定「limit 降到 20 省请求」或「换入口补深度」。判据：改后同一时刻 `limit=20` 与 `limit=120` 的唯一标题数应显著不同，且 CLS 窗口跨度 >2h |

### 7.1 停摆根因实测（2026-09-26，逐日扫 `data/got_daily/*/unified.json` 的 `market_regime`）

**不是「市场未切换」，是两层缺陷叠加使确认切换无法达成：**

1. **确认死锁（主因）**：自 **0910** 起，归档 `regime` 每日恒为 `transition`（上一交易日→今日均相等，即情形 1/3），但 `transition_pending` 在 0914=bull / 0915=bear / 0916=bull / 0918=bull 之间**日日交替**——说明 Node 1 每日算出的 raw regime 在 bull↔bear 之间高频振荡，**从未连续两日落在同一非-`transition` 值**⇒ 情形 2（`raw==prev_pending` 确认切换）永不触发，状态机被永久钉在 `transition`（`dwell_days` 一路从2累到 12）。两日确认机制本为去噪，但遇振荡信号会锁死。
2. **计数器语义缺陷（即 OPEN-C1 时间炸弹的实装形态）**：`transition_count`（`aggregator.py:638-642`）统计的是 `load_regime_state_history(20)` 回读的 **`[日期, regime]` 序列相邻变化次数**——用的是状态机**输出值**而非「确认切换事件」。因 0910 后输出被钉住不再变化，计数只能靠 0910 前的波动存量支撑（11→...→5），随旧高波动日逐日滚出 20 日窗口单调衰减且**无法回补**⇒ 下一交易日必跌破 5，触发仓位惩罚自行翻转。

> 修正旧认知：0827–0910 期间确认切换确实发生过多次（0901 bull→transition / 0902 →bear / 0904 →bull / 0910 →transition 均 情形 2 命中），所以「自 0827 零切换」仅对 **0910 后**成立。条件 3 当时给的「字面擦边未跌破」仍成立，但机制上已确定后续必跌破。
> 修法方向（提出时）：① 计数器改统「确认切换事件」（状态机自记而非回看输出 diff）；② 振荡保护；③ 重标阈值 + 窗口限定为状态机生效日后（OPEN-C1）。取证脚本：本次为一次性扫描，已删。
> **2026-09-26 拍板并实施**：①② 已做（迟滞豁免 + 事件列表），③ 未做（阈值 5 保持原值，OPEN-C1 继续观察）。

**实施记录（2026-09-26，拍板：迟滞豁免；计数口径：事件列表 + 窗口计数；带回滚开关；同日代码复审修正）**：
- `schemas.MarketRegime` 新增 `pinned_days` / `transition_events` / `regime_switch_exempt`（默认值向后兼容，旧归档无需迁移）；`persistence.load_previous_regime_state` 回读新字段，新增 `seed_regime_transition_events`（旧输出相邻 diff 作迁移种子）
- `aggregator._apply_regime_state_machine` 新增**迟滞豁免分支**（复审后合并原「候选再现/换挂」两条行为一致的分支）：连续情形 3 钉住 `pinned_days ≥ REGIME_PINNED_EXEMPT_DAYS(=3)` 时直接信任当日 raw（放弃两日确认）⇒ 打破交替死锁；脱钉后纯交替信号被迟滞抑制（输出锁在首个脱钉值），持续两日的真实信号仍按情形 2 正常确认——**非强锁**；豁免日归档标 `regime_switch_exempt=True`（R2 复盘区分两日确认 vs 单日强切）
- `transition_count` 改统**确认切换事件**：事件日期 append 进 `transition_events` 随归档落盘，计数 = **日期区间**窗口（历史最早日..今日，含当日）内事件数，同日重跑幂等不重复 append；旧归档无事件记忆时迁移种子**播种进列表**续记（切换日计数只增不归零，读数与旧 diff 口径无缝衔接）；`[]`（已迁移）照落与 `None`（未迁移/回滚期）区分
- 回滚开关 `DISABLE_REGIME_OSCILLATION_FIX=true` → 无豁免 + 输出 diff 计数 + 不记事件（避免半新半旧；关闭后事件链从迁移种子重建）
- 回归：`tests/test_node6_regime_state.py::TestRegimeOscillationFix` 8 例（含 0910 交替链路复现 / 事件窗口与幂等 / 种子续接 / 迁移空列表 / 开关回退）；got 域 405 全绿

> **⚠️ 2026-10-11 增量证据（审查 [`reports/got_audit_20261011.md`](../../reports/got_audit_20261011.md) §1.2）：豁免对「transition 夹层交替」形态无效，钉死持续**——
> §7.1 修复假设的振荡形态是「raw 在 bull↔bear 间日日交替」；六归档日实测出**第三种形态**：raw 序列呈 `bear → transition → bear → transition…`，即 raw 回到 `transition`（== previous 输出）时走情形 1（`aggregator.py:738-743`），**清 pending 同时把 pinned 归零**。铁证：0928 `pinned=1/pending=bear` → 0929 `pinned=0/pending=None`；1008 `pinned=1/pending=bear` → 1009 `pinned=0/pending=None`。pinned 在 1↔0 摆动，永远到不了 `REGIME_PINNED_EXEMPT_DAYS=3`，豁免分支（:756）永不进。regime 自 0910 起连续钉死 `transition`，dwell 0928=13 → 1009=**17**。`transition_count` 已随事件窗衰减至 3（<5，×0.8 惩罚与 range_reversal 现已实际生效——与 OPEN-C1「时间炸弹」预判同向但属事件列表口径的自然衰减，非缺陷）。**影响面更正（2026-10-11 复核）**：钉死的仅是 Node 6 输出 `unified.market_regime.regime`；bear 收手闸门**不受抑制**——`portfolio_decision.py:4021-4024` 明文只认 Node 1 自产 `market_state.regime`（防 Node6 迟滞漏口的设计），1009 实测 Node1=bear。真实下游影响 = `regime_scale`（Node 6 regime_score 路径）与依赖 Node 6 输出的展示/复盘口径。`transition_events` 仍为 20260901/0902/0904/0910 四条未变。处置方向与候选修法见 §7 #14（归负责人拍板，本条仅登记增量证据，不翻 §7.1 既有拍板）。
| — | ~~`A-P0-4`（monitoring 按日去重）效果未验证~~ | ✅ **已结**（2026-09-14）：沙箱实测 + 09-14 归档旁证确认有效，见 [`verification.md`](verification.md) §6 |

> 另有一条**曾被公开撤销的错误断言**记录在 `archive/agent_glue_plan_0903.md` §9：原断言"`base_position` 是死参数"曾在写作阶段被错误撤销（查错了文件），**撤销作废**——`aggregator.py` 的 `base_position` 确是死参数。

---

## 8. 文档层缺陷（非代码）

- **同日多次 GOT 运行归档互相覆盖**（2026-10-08 登记，详 [`plans/加速末期识别缺陷分析_20261008.md`](plans/加速末期识别缺陷分析_20261008.md) §五）：`archive.py` 按日覆盖写 `data/got_daily/YYYYMMDD/`，当日重复运行仅存最后一份快照；9/23 案例中「当天多次跑、早先推荐被覆盖」导致买入决策追溯不可考。修复方向：`YYYYMMDD/run_HHMM/` 分目录或 `meta.json` 记录当日运行次数与各次 allocation 摘要（独立小项）。**✅ 已拍板（2026-10-15 负责人选「meta 记次」）**：`meta.json` 记当日运行次数 + 各次 allocation 摘要，**下游零改动**（分目录方案否决：可追溯性最完整但归档消费方全要跟改动面不成比例）；具体字段设计随实施稿出 **〔2026-10-15 已实施：`archive.py` 新增 `_read_meta_safe`（损坏/NUL 消毒 try/except）+ `_build_allocation_summary`（≤10 条 `{symbol,name,action,target_value,weight}`）+ `_build_meta` 增 `runs` 数组 append（`run_seq` 当日 1-based 递增 / `run_at` ISO 时间戳 / `phase` phase1→full 双阶段 enrichment / `position_ratio`），tmp+rename 原子写，现有字段（funnel_stats 等）全保留、下游零感知；单测 `tests/test_archive_run_counter.py` 10 例；runs 追加为读-改-写非并发安全（同日双进程并发写可丢条目，串行运行有效——9/23 案例若系并发触发需人工对账），phase1-only 日 runs 条目停在 phase1 属预期呈现；观测性元数据未加开关〕**

| # | 问题 | 事实 |
|---|---|---|

| 1 | ~~**索引层失效**~~ | ✅ **已结**（2026-09-17 文档重排）：`docs/INDEX.md` 重写为三区全量索引，`docs/custom/` 已撤销（GOT 篇入 `got/archive/`，非 GOT 篇入 `archive/plans/`），诊断/设置/集成/规则文档全部收录并登记「新增文档须同步登记」约束 |
| 2 | ~~**死链**~~ | ✅ **已结**（2026-09-17）：根 `CLAUDE.md` 链接已改指 [`docs/AGENTS.md`](../AGENTS.md)；根 `AGENTS.md` 仍不存在（`docs/AGENTS.md:55` 要求二者为软链接关系，属治理域遗留项，不在文档层解决） |
| 3 | ~~**`docs/CLAUDE.md` 过期**~~ | ✅ **已结**（2026-09-17）：正文（选股系统 Phase 1–5 实施记录）整体归档至 [`archive/plans/screener_phase_devlog.md`](../archive/plans/screener_phase_devlog.md)，原位置改为重定向页指向 `docs/AGENTS.md` 与新结构 |
| 4 | **`CHANGELOG.md` 混段** | ✅ **已结**（2026-09-17）：`[Unreleased]` 拆为「本地工作（GOT 及仓库自维护）/ 上游同步」两子段（拆分实算 23 + 30 条，原记 19+28 为旧快照）；`## GOT 架构实施记录` 节保留原位并加历史流水说明 |
| 5 | ~~**文档状态字段过期**~~ | ✅ **已结**（2026-09-17）：`archive/plan_got_timeseries_enhancement.md` 状态头「待评审」已改为「已实施并归档（commit `03bb3d1`）」 |
| 6 | ~~**未纳入版本控制的验收脚本**~~ | ✅ **已结**（2026-09-26 核验）：`git ls-files scripts` 实测 **11 个 `verify_*.py` 全部已入库**（common / flow_archive / glue_metrics / layer_b_consistency / position_sizing / remote_data_sources / risk_fix / same_day_idempotency / t5_alignment / ths_integration / ths_syntax）。⚠️ `.gitignore` 的 `verify_*.py` 通配规则仍在，负向例外仅显式列了 4 个 0911 手具——其余 7 个系 force-add 收录，未来新建 verify 脚本仍会被静默忽略，规则本身是否收紧属治理决策，不在本清单裁决 |
| 7 | ~~**未跟踪工具**~~ | ✅ **已结**（2026-09-14）：`scripts/export_glue_family_audit.py`（M3 人工抽查工具，702 行）已入库，commit `0ac5252` |
| 8 | **附录 A 基线不可复现（R-D2 FAIL）** | `archive/got_layer_d_plan_0911.md` §附录 A 的四个子计数与实算不一致。**2026-09-26 收口复算**（A6 阶段 2 后）：① `divergent_trigger_days` 实算 **6** / 文档 **0**——退役后 `divergent` 改由 glue `capital_read=low` 产出，0917 起 6 日有触发，基线测的是规则时代，语义已换；② `ambush_pool_saturation_days` 实算 **8**（顶格日共 15 天）/ 文档 **≥10**——基线数据源未落盘（D-P2）仍无法复核；③ `dead_signal_count` 实算 **2**（E5/E11）/ 文档 **4**——基线早于 D-P14 删 E10；④ `dead_branch_count` 实算 = 文档 = **1** ✅。R-D2 维持「文档缺陷」定性：输入是过期基线而非代码状态，四项差异均可归因；建议下次触及 `got_layer_d_plan` 时整体重标基线，不单独立项。**〔2026-10-10 重标——只算得起脚本化的两项；全 52 个归档日 20260724…20261010，脚本 `.review_tmp/_rd2_rebaseline.py` 只读〕** ① `divergent_trigger_days` = **11 日 / 154 条**（unified `capital_check=="divergent"`），且 **全部落在 A6 转正后（0917 起）**⇒「规则时代 0 命中」定性不变；另 glue 侧对照口径（`agent_glue.strengths.capital_read=="low"`）= **17 日 / 217 条**，两者不是同一个量（前者是消费后的判定值、后者是 glue 自报读数），不得互证。② 顶格日（`ambush_reservoir` 规模 ≥ `RESERVOIR_MAX_SIZE=15`）= **20 日**（0926 所记 15 日已过期），**最长连续 8 日不变**；池规模取值集合 `{0, 8, 9, 12, 14, 15}`。③ `dead_signal_count` / ④ `dead_branch_count` 属**代码级人工清点**（非脚本可算），本轮不擅自给值，仍需单独一次全量清点 |
| 9 | ~~**文档目录漂移**~~ | ✅ **已结**（2026-10-10 文档治理整理，详 [`docs/CHANGELOG.md`](../CHANGELOG.md) `[Unreleased]` 置顶 [文档] 条）：四项同时收口——① `docs/got/` 顶层混放 8 份完结过程稿（audit/decision_brief/cp12/cp13）→ 已移 [`archive/`](archive/) 并逐处改指带路径引用（含 `src/got/`、`scripts/`、`tests/` 注释），顶层现只剩四份清单 + 一份**待拍板**简报（OPEN-C3）；② 仓库根目录双地存放 6 份 PLAN/审核/报告/审查稿（此中被 `.gitignore` 逐条忽略或从未入库）→ 已入 archive 并补状态头，`.gitignore` 两条规则作废；③ **唯一整块待批准计划 `竞品经验补强计划_20261006.md` 一直 untracked** → 已首次入库；④ 索引漏登（`got/README` 缺入场分道总计划与竞品补强两行、INDEX 二区未标 plans 状态、“§7 共 6 条开放裁决”与现状不符）→ 已重建。**防再漂移机制已入 [`docs/AGENTS.md`](../AGENTS.md)「文档治理规范」七条**（计划单一落点 / 过程稿完结即归档 / 状态头强制 / 索引同步义务 / **影子线必登判据** / 待拍板件例外 / 交付前死链自检） |
| 10 | ~~**影子线判据无人登记**~~ | ✅ **已结**（2026-10-10）：MEG / FTS / FXG 三道买入侧影子闸门于 10-09~10 合入时，**只写了 CHANGELOG 与分析稿附录，未进 [`verification.md`](verification.md)**——按 §0.1 口径即「验收红线只能量已实施的东西」的反面案例（无判据无产物登记 = 实质无人验收）。现已在 [`verification.md`](verification.md) 顶部新增专节登记开关缺省值、影子产物、读数工具与转正门槛；后续新闸门适用 AGENTS.md 条款「只写 CHANGELOG 不算登记」 |

| 11 | **离线复算碰到半截损坏归档会静默少一天**（2026-10-10 发现） | `data/got_daily/20260917/portfolio_decision.json` 物理截断（13,578 B，在 `"timestamp":` 处无值无闭合，`json.load` 直接 `JSONDecodeError`；本轮取证脚本就在此中断）。属 `_atomic_write_json`（tmp + `os.replace`）改造前的历史遗留。处置：**不改历史文件（改了就是改证据），但任何扫归档的脚本必须 try/except + 显式记「该日不可读」**，否则多日统计会静默丢样本而得错结论（先例：回测复用磁盘缓存未校验覆盖完整性→假阴性误判证伪）。其余历史日是否同类截断尚未扫——低优先，下次大型复算顺手带出 |
| 12 | **20261010 孤儿归档 + `date.today()` 双写入点**（2026-10-11 审查发现）→ ✅ **已实施（2026-10-14，修法①·实例态变体）**：`data/got_daily/20261010/` 仅含 1 个文件 `candidate_pool.json`（周六 23:19 产出），无 meta/node JSON——生产链路周六会被 `NonTradingDayError` 拦（`orchestrator.py` 交易日检查在 Phase 2 之前），必为**绕过 orchestrator 的手动调用残片**；1009 侧同源：`candidate_pool.json` mtime 10-09 **23:59:58**，与引入该快照函数的提交 `49274d9`（10-10 00:00:55）仅差 57 秒，同为带外验证运行。根因：`portfolio_decision.py` 两处直写 `data/got_daily/` 用 `date.today()` 而非上游 `target_date`——`_save_shadow_records`（shadow_* 五件套）与 `_save_candidate_pool_snapshot`。且残片内容因 F-1（§1.A 表尾）全为废数据。〔verification.md:41 已有事实记载（10-10 目录仅 1 文件）但未定性缺陷，本条补齐定性〕 | **修法①拍板并实施（2026-10-14）**，选**实例态变体**而非加参：`__init__` 增 `self._as_of: Optional[date] = None`，`run(as_of=...)` 头部写入（orchestrator `:254` 本就传 `as_of=target_date`，通路现成零新接口）；两个 `_save_*` 写入点直读 `self._as_of or date.today()`（快照 `record["date"]` 字段同改）。不加参理由：`_save_candidate_pool_snapshot` 调用点在 `_score_candidates` 内部，加参要波及 `_score_candidates` 签名与测试桩形参面；实例态沿 `self._last_funnel_stats`/`self._bear_gate_shadow` 既有交接先例，改动面最窄。缺省兜底 `date.today()`＝旧行为逐字节不变（基线实例等未跑 `run()` 的直调安全）。生产当日 `as_of==today()` 零行为变化；带外跑历史日/重放 harness 的产物落业务日目录（正确语义）。修法②（孤儿检测告警）不在本条范围、可另立小项。两份残片保留不删（证据 + 修复落地日起新档自愈）。测试：`test_fxg_veto_baseline_pair.py` 新增 `TestSaveSnapshotAsOf` 三例（None 兜底 today / 显式历史日落业务日目录 + 墙钟日不产 / shadow 五件套同面 tombstone）；conda 与 .venv 双 104 passed（四套）。详 [`reports/got_audit_20261011.md`](../../reports/got_audit_20261011.md) §2.2 |
| 13 | **排期批 4/5 影子五线无判据登记（§8 #10 同谱系复发）**（2026-10-11 审查发现）：`sell_source_shadow` / `risk_override_shadow` / `exposure_enforce_shadow` / `signal_size_shadow` / `mature_reduce_shadow` 五条影子线自 0928 随批 4.1/5 上线，`verification.md` 全文 grep 零判据节——早于 10-10「影子线必登判据」条款上线，属条款未回溯的漏网。实测读数（六归档日）：`risk_override` 6/6 present；`sell_source` 仅 1008/1009 present、其余 null；`exposure_enforce` 0930/1008/1009 present；`signal_size` 仅 0930 present；`mature_reduce` 1008/1009 空列表 `[]`、其余 null——**`[]` vs `null` 的语义差异**（跑了没命中 vs 没跑）未在任何文档定义 | 按「影子线必登判据」条款把五线判据补进 [`verification.md`](verification.md)（产物键、读数方式、null/[] 语义、转正门槛；数值归负责人）；本条挂号在册直至补登完成。详 [`reports/got_audit_20261011.md`](../../reports/got_audit_20261011.md) §2.3。**〔2026-10-12 已结（A1 #3/#4）：五线语义与转正门槛四要素齐——`mature_reduce_shadow` 改三态 dict（WI-P-6）；3b 定了门槛（≥10 有效样本日 + 11 类分层抽查一致率 ≥80% + 零条误判 veto_buy；现 6 个有效日，到期即可测）；持仓侧四条（sell_source / exposure_enforce / signal_size / mature_reduce）冻结，去留归 WI-P-7〕**
| 14 | **`GOT_A6_ENABLED` 缺 `.env.example` 登记**（2026-10-11 审查发现）：`.env` 15 个生效 `GOT_*` 键逐一对照，其余 14 个（含 10-09 新增的 MEG/FTS/FXG 全家 + `GOT_TRADABILITY_GATE`/`GOT_AMBUSH_G4_FREEZE`）均以「注释默认值 + 说明」形态在 `.env.example` 在册；**仅 `GOT_A6_ENABLED`（`.env:869=true`，A6 阶段 1 转正的主链路门、fail-fast 回滚键）完全缺席**——新环境按 example 部署会静默失去 A6 消费（`GOT_A6_ENABLED` 缺省 true 由 `catalyst_config.py` 兜底，故实际后果是回滚键不可见而非链路失效） | ✅ **已实施（2026-10-12，A1 #2 选 A）**：`.env.example` GOT Track B 段头新增【A6 / glue 全家】块——实际发现缺的不止一个键，`AGENT_SEMANTIC_GLUE_ENABLED/_SHADOW/_IN_REPLAY` 三个也从未在册，已一并补登（全为注释行，不改任何默认值）。登记措辞按 §4.3 重写后的真话写（“不是回滚键，设 false 即 raise”） |
| 15 | **A6「回滚开关」的四处同文矛盾**（2026-10-12 实施 #14 时发现，属文档说谎而非代码 bug）：同一句假承诺写在 ① `catalyst_config.py:207`（“false 或 SHADOW=true 均可回到影子期『归档不消费』”）② `catalyst_config.py:220`（“false = 完全回退到影子期行为”）③ [`backlog.md` §4.3](backlog.md) 整张三态表（含“ENABLED=false → `status=S6_disabled`”）④ `tests/test_a6_wiring.py::TestC3` docstring（“验证单 env 变量回滚即可回到影子期”）。实装：`aggregator.py:259` 对 `not GOT_A6_ENABLED` 直接 raise，`:1305` 对 `not AGENT_SEMANTIC_GLUE_ENABLED` 同样 raise，SHADOW 只影响日志与 `[SHADOW]` 标记不拦消费（`:1432`/`:1562`/`:1661`）；而规则三件套已随 A6 阶段 2 退役 ⇒ **已无影子期可回**。C3 测试绿是因为它直调 `_build_sector_intel` 绕开了 `run()` 守卫——与同日 Node 4 prompt 崩溃同谱系（承诺只在被绕开入口的路径上成立） | ✅ **已收口（2026-10-12 负责人选 A：承认不可回滚）**：四处文字全部改为真话 + 新增 `test_run_rejects_a6_disabled` 锁住“false 即 raise”语义。**保留 fail-fast 本身不改**（选 B“重建退路”已否决：规则三件套不在，退路通向的是中性垫底态，等于把 09-26 裁决推翻）；若日后真需热回滚，前置是先重建规则侧兜底（属大改） |
| 16 | **FXG 基线实例的裁判产物缺判据落盘**(2026-10-21 复核 20261020 归档发现): 基线实例(FXG 双跑对照)当日 4 票走完新裁判(601778/603619/002946 insufficient_evidence、300164 llm_uncertain,见 verification.md「2026-10-20 实跑」节),但 `data/got_daily/20261020/` **无任何基线实例裁判产物**——唯一落盘 `portfolio_decision.json.sector_verify_unverified` 仅 601778 一票,其余 3 票裁决(尤其唯一的 llm_uncertain)无判据可复算。属 §8 #10/#13 同谱系(只写结论不落产物)。结构性耦合:改捕获顺序会污染 FXG 对照本身(基线须跑 FXG-off 原模式,清标签顺序已在 verification.md:142 登记)。处置:**挂起待查**——待下个 EXCLUDE_BASELINE_SHADOW+veto 双跑日确认是否复现,复现则基线实例需独立落 `sector_verify_unverified` 留痕(纯观测) |

---

## 9. 红线与验收脚本自身的缺陷

被移出 shadow 文档的 4 条，加复查中新发现的 1 条，共 5 条。

| # | 项 | 缺陷 |
|---|---|---|
| 1 | **R-D1 口径自相矛盾** | `archive/got_layer_d_plan_0911.md` §6 的**定义**是「报告中每个**已修复/已解决**声明都附一条可复算证据」= **窄口径**；但同节**基线明细**把 9 条「待修」全算进去了 = **宽口径**。15 项里只有 P0-1 是「已修复」声明 ⇒ 窄口径 `unverified = 1`，宽口径 `= 8`（脚本输出 9，多算 1，见 #4）。**宽口径下「如实标注待修」反而被罚**，与「可复算率」这个名称的语义相反 |
| 2 | **R-D1 是 burndown 而非验收红线** | 它的 9 项读数**全部由未实施工作决定**（见 §2 处置表：待退役 4 / 延后 1 / 挂起 2 / 降级 1 / 改归属 1）。A6 退役一落地，4 项随 §6.1 删除自动消解 ⇒ **R-D1 → 0 是 A6 的副产品，不是 A6 的前置任务** |
| 3 | **R2 把市场事件当验收条件** | 「出现 `previous_regime != regime` 的归档日 ≥ 1 天」。按状态机设计（`aggregator.py:583-590`），`prev != cur` **只在情形 2（确认切换）**发生，其余两情形**按设计就相等**；自 08-27 接线以来 0 次触发。**零切换无法区分「市场没切换」与「情形不可达」**，两种解释都不可由该红线区分。✅ **已收口（2026-09-14）**，见 §9.1。<br>⚠️ **§7.1 后（2026-09-26）补充**：迟滞豁免分支也可产生 `prev != cur`（单日强切），豁免日以归档字段 `regime_switch_exempt=True` 区分——R2 复盘需将豁免日单列或剔除，否则「≥1 天」可被强切假性满足 |
| 4 | ~~**`check_audit_claims.py` 把修复前归档当失效证据**~~ ✅ **已修（2026-09-14）** | P1-5 被判 `INEFFECTIVE`，理由「修复代码尚未产生修复后归档，20260904 仍可复现重复」——**该理由不成立**：修复于 commit `8ad119b`（**09-12**）落地，`20260914` 即修复后归档且当日 ≥ 2 跑，其 `reasoning.md` 中「Node 7」仅出现 1 次（逐日实测见 §2 注）。<br>⚠️ **原记「根因：脚本不区分 pre-fix / post-fix 归档，只扫全量找复发」有误**：实测 `check_p1_5` **本来就有**分流 `recent = [d for d in duplicates if d.split("×")[0] > "20260901"]`，只是**阈值写的是 0901**，而修复落地在 0912 ⇒ 修复前的 0904 被判进了「之后」。真正的修法是改一个日期字面量，不是加分流。<br>**已修**：阈值提取为常量 `P1_5_FIX_DATE = "20260912"`（注明 commit `8ad119b`）⇒ **R-D1 实跑读数 = 8**，与本节预期一致 |
| 5 | **R5 与 `signal_dates` 的设计语义冲突** | R5 要求同 `(type, date)` 至多 1 条；但 `persistence.py:709-711` **有意**按当日信号出现次数逐条落盘（`for _ in range(count)`），`persistence.py:713-716` 的 `signal_count_30d` 正依赖该计数。当前 7 组重复全部是**修复前**的历史条目（去重只剔 `date == today_str`，历史条目靠 30 日窗口裁剪）⇒ **预计 2026-10-11 起自动归零**（最晚重复日 09-10 滚出窗口）。⚠️ 若某天单次运行就产生 ≥2 条同类信号，R5 会**再次** FAIL —— 那时是定义与实现语义打架，**需裁决「按次」还是「按日」** |
| 6 | **R-B8 的字段清单含跨日状态机输出**（2026-09-14 干跑发现） | `check_r_b8_r_b9`（`scripts/verify_layer_b_consistency.py:217-243`）把 `unified.market_regime.{regime,dwell_days,previous_regime,transition_count,transition_pending}` 归入「**应不变**字段」——只有 `classification` / `dimension_scores` / `frame_group_lookup` 三个分支被分流出去。但 `market_regime` 是**跨日状态机**，输入为 `load_regime_state_history(days=20)`：回放跑在**今天**（窗口 `0817…0914`）、原归档跑在当日（窗口不同）⇒ **输出必然不同**。而 `verify_same_day_idempotency.py` 的 docstring 自己写过「回放不含状态推进」。⇒ **R-B8 在回放语义下不可能 PASS**，属**判据与手段不匹配**，不是实现缺陷。干跑实测：喂 `20260903` 那对得 7 项差异，其中 5 项全来自 `market_regime.*` |
| 7 | **批次 B antibias 的转正判据无「有样本」前提**（2026-10-12 实跑发现） | 判据写的是「影子 ≥10 交易日 + `counter_thesis` 非空率 >80%」，但 `antibias._collect_actionable_sectors` 只取 `is_holding` 或 action∈(`buy_trend`,`buy_dip`,`hold`)；10-12 实测 `unified_scoring` 3 行全 `watch` 且账户空仓 ⇒ 函数 `return None`，**不落 `shadow_antibias.json`、也不记任何日志/告警**。⇒ 在空仓 / 全 watch 的行情日该计时器**根本不累加且无从知道为何没产物**——属「判据与产物产生条件不匹配」（与 §9 #3 R2「把市场事件当验收条件」、FXG「暂无读数 ≠ 证伪」同谱系）。修法：判据补「仅计有买入/持有标的的交易日」+ 产物侧在无标的时也落一行 `{skipped_reason: no_actionable_target}`（纯观测，不触决策） **〔2026-10-15 拍板：按修法两半实施〕**——判据补「仅计有买入/持有标的的交易日」+ 产物侧无标的日落一行 `{skipped_reason: no_actionable_target}`（纯观测）；实施归下轮 WI **〔2026-10-15 已实施：`antibias.py` run_antibias 无 actionable 分支改落 skipped 观测行（skipped_reason + note + 空 items + 产物落盘）；promotion_precondition 补「仅计有买入/持有标的的交易日」；test_antibias 重写断言产物非 None + skipped_reason；回归 6 passed〕** |

### 9.1 R2 的低成本收口 ✅ 已实施（2026-09-14）

`tests/test_node6_regime_state.py` 的 `test_confirmed_switch` **已经**用合成 `prev_state` 构造了情形 2，
但原先只断言了 `regime` / `dwell_days` / `transition_pending` —— **恰好漏掉 `previous_regime`**，而它正是 R2 唯一的观测量。

**已补** `self.assertEqual(result.previous_regime, "bull")`（情形 2 是唯一会让两者不等的路径），
R2 遂从「等市场切换」变为「每次跑测试都验」。

---

## 10. 复现命令

```bash
# 四层修复的当前状态（同日两跑 / B 层一致性 / 红线复算 / 声明可复算率）
# ⚠️ --runs 需要【两个】快照目录；只传字面量 --runs 会 argparse 报错
python scripts/verify_same_day_idempotency.py --runs data/_run1 data/_run2
python scripts/verify_layer_b_consistency.py
python scripts/verify_glue_metrics.py --date 20260910   # ⚠️ 无 --all；R-C3 十锚点由 --date 触发，只接受 --date/--json/--spearman-method
python scripts/check_audit_claims.py

# 0902 对账基线中的 P2-3（买入预算归零）
python -c "
import json,glob,os
for p in sorted(glob.glob('data/got_daily/2026*/portfolio_decision.json'))[-26:]:
    d=json.load(open(p,encoding='utf-8'))
    print(os.path.basename(os.path.dirname(p)), d.get('risk_assessment',{}).get('position_limit'))
"

# 未纳入版本控制的脚本
git check-ignore -v --no-index scripts/verify_*.py

# 本轮收口的三项（R-C1 / R2 / M3）
python -m pytest tests/test_node6_glue.py::TestGlueFailureSamplePersistence -q   # R-C1：S1/S2 落盘
python -m pytest tests/test_node6_regime_state.py::TestApplyRegimeStateMachine -q  # R2：情形 2 断言
python scripts/export_glue_family_audit.py                                       # M3 材料 → data/glue_family_audit/family_audit.html
```

---

*生成日期：2026-09-14*
*修订：2026-09-14 —— §0 明确「未实施」的六类处置与验收红线判定标准；§2 由「10 项未修」改为 **15 项处置表**（真·未排期 = 0）；§8 增 R-D2；新增 §9 红线与验收脚本自身的缺陷（含 R-D1 正确读数 = 8）；§7 结掉 A-P0-4 并换入 `signal_dates` 口径裁决项；修正 §10 的 `--runs` 命令。*
*修订：2026-09-14（第二轮）—— §1.A 补 `ambush_position_snapshots` 0 行的复核结论（是下游症状，不是 P4 证据缺口）；P4 行补代码位置漂移提示（`:1933` → `:2016`）。*
*修订：2026-09-14（第三轮，影子期）—— §1.C C-P9 由「✗ 未落地」改判为 **两半均已落地**（字段 `schemas.py:1086` + prompt `aggregator.py:824`）；§7 裁决 #2 结掉 `GlueStrength.basis` 一半、仅留 `mention_source`；§8 #7 M3 工具已入库并结项；§10 修正 `verify_glue_metrics.py --all`（脚本无该参数）。*
*修订：2026-09-14（第四轮，修正轮）—— §9 #3 与 §9.1 标注 R2 **已收口**（测试补断言）；§9 #4 **改判已修**并**更正根因**（脚本本有 pre/post 分流，错的是阈值 0901 → 实为修复落地日 0912，已提为常量 `P1_5_FIX_DATE`；R-D1 实跑读数 = 8）；§1.C C-P11 样本描述更正为「文件 2 / 去重 1 / 有效 0」；§7 新增裁决 #4（存量 4 份测试污染产物是否清理）；§10 增 R-C1 / R2 / M3 三条复现命令。*
*修订：2026-09-14（第五轮，C-P6/C-P7 落地）—— §1.C 的 C-P6 / C-P7 由「✗ 未落地」改判 **✅ 已落地**：`scripts/verify_glue_metrics.py` 主口径切换为 glue 侧（M1）/「其他」回收率（M6），规则侧降为对照列与观察项，**退出码与 R-C3 十锚点均不变**；⚠️ 只解除死锁、不解除 M1 不可达。同步收口 `verification.md` §3 与 `archive/agent_glue_plan_0903.md` §8.1（自注 ③「尚待落地」已结，并更正「回收率 ≠ M6′ 覆盖率」这处口径混用：分母 11 vs 32）。M1 / M6 达标判定仍归负责人，脚本不代判。*
*修订：2026-09-14（第六轮，首跑实测）—— 新增 **§1.F 验收工器的能力缺口**（两项：`--got-replay` 只跑 Node 6 ⇒ 验不到 B 层所在的 Node 2 且缺 `portfolio.*`；Phase 2 路径不落 T1 归档）；§9 增第 6 条（**R-B8 把跨日状态机输出 `market_regime.*` 归入「应不变」字段 ⇒ 回放语义下不可能 PASS**，属判据与手段不匹配）；§7 增裁决 #5（该字段去留）与 #6（R-B8/R-B9/R-C7 是否在现工器下继续推进）。*
*修订：2026-09-17（文档结构重排）—— §8 文档层缺陷 #1/#2/#3/#4/#5 全部收口 ✅：`docs/INDEX.md` 重写为三区全量索引、死链修复、`docs/CLAUDE.md` 归档并改重定向页、`CHANGELOG.md` [Unreleased] 拆「本地工作/上游同步」两子段（实算 23+30）、`plan_got_timeseries_enhancement.md` 状态头更正。本仓文档物理归位：旧项目基底 → `docs/guide/`，GOT 现行 → `docs/got/`（本文件即 `got/backlog.md`），GOT 归档 → `docs/got/archive/`，非 GOT 已完结计划 → `docs/archive/plans/`。§8 #6（未跟踪 verify 脚本）为代码资产，不在本次文档重排范围。*
*修订：2026-09-26（R-D1 收口轮，A6 阶段 2 后复算）—— §2 原「待退役」4 项逐条更新：P0-1 / P0-2 → ✅ 随退役消解（脚本实算证据行同步消歧），P0-5 → ✅ 自愈（近 12 日池规模 0–5，池空不可复现），P2-1 → 挂起待裁决（T5 对齐层接线后重判保留、字段活消费，「随退役消失」归属作废，转 §7 裁决 #8）；统计行同步（了结 6→9，归属 9→5）。§2 注补 R-D1 最新读数：脚本 `unverified = 7`（基线 10）。§8 #8（R-D2）刷新为 0926 四子计数实算（divergent 6/饱和 8/死信号 2/死分支 1✅），维持「文档缺陷」定性。D-P9 行补复算值。R-D1 / R-D2 收口完成，脚本仍 exit 1 系基线对照语义（非代码问题）。*
*修订：2026-09-26（§7.1 实施轮）—— 裁决 #7「真·待实施」→ ✅ 已实施：regime 状态机振荡修复（`pinned_days` 迟滞豁免 + `transition_events` 事件列表计数 + `DISABLE_REGIME_OSCILLATION_FIX` 回退开关），详见 §7.1 实施记录；OPEN-C1 标注「语义已修、阈值未重标」。回归 `TestRegimeOscillationFix` + got 域全绿（例数/域读数以复审修正轮为准）。*
*修订：2026-09-26（§7.1 复审修正轮）—— 代码审核发现并修复：**Critical①** 迁移种子改播种进事件列表 + 窗口改日期区间（含当日），消除升级后首个切换日 `transition_count` 一夜 5→0 静默翻转 ×0.8 惩罚与 `range_reversal`；**②** 合并「2-豁免/3-豁免」冗余分支（含错误日志文案），新增归档字段 `regime_switch_exempt` 使豁免强切可复盘（§9 #3 同步加注）；**③** `[]`（已迁移）照落与 `None`（未迁移）区分，补种子续接/迁移空列表两回归例；**④** 测试数订正为 8 例、got 域 405。未修缓办：⑤事件链断链回溯（回滚开关不可逆已在开关文案说明）、⑥新字段未入 R-B8/幂等验收清单（已随裁决 #5a 处理：market_regime 输出字段含新增者移出不变组、按设计 SKIP）、⑦回读归一、⑩阈值重标（归 OPEN-C1，已拍板 a 待样本齐后重标）。*
*修订：2026-09-26（本清单核查收口轮，负责人裁决结项两项）—— **§8 #6**「未纳入版本控制的验收脚本」→ ✅ 已结：`git ls-files scripts` 确认 11 个 `verify_*.py` 全部入库（原记「仍有 6 个未入库」过期），并补注 `.gitignore` 通配规则仍在、7 个系 force-add 的残留治理提示；**§1.E**「注释与实现不符（`:2837-2838`）」→ ✅ 已自愈：位置漂移至 `nodes/portfolio_decision.py:3819-3821`，注释已如实描述 fallback mainline + 反推移除（D-P13），剩余争议（fallback 取档方向）收敛至 §7 裁决 #1，本行不再单独跟踪。两项结项依据均为当日代码/git 实测，非推断。*
*修订：2026-09-26（三类未结项分诊执行轮·第一批——零行为变更项）—— **D-P2** skipped_reason 已落（`aggregator.py:2386-2397` gate_funnel 各闸补 skipped/skipped_reason + `_gate_stat` 唯一计数入口，死闸不再虚计 evaluated；单测 `tests/test_node6_ambush_funnel.py`）→ §1.D 行标 ✅；**D-P5** 已由 D-P2 承接→ 标 ✅；**D-P12** binding_count 已落（`portfolio_decision.py:219-241` 从 allocation 反推，仅留痕不参与决策）→ 行更新；**C-P8** 纯注记已落（`verify_glue_metrics.py` docstring 三项口径声明 + layer_c_plan §6.1 + verification.md §3 同步，R-C3 逐字节不变）→ §1.C 行标 ✅。**§1.F.b** Phase 2 不落 T1 归档 → 标 ✅ 已自愈（shadow_t1.json 6 日实测）；**§1.F.a** 维持开放，加注「文档层已诚实化，扩链路归裁决 #6」；**§7 #2** nga_mention 标半结（`schemas.py:544` 注释层已落，接线待拍板）。**本批零行为变更**（funnel 仅触计数行、binding 仅留痕、C-P8 仅 docstring/文档）；回归：定向 64 passed（含新增 5 例）+ portfolio 32 passed + R-C3 逐字节一致。C-P11 回填/C-P12 变体隔离（第二批）与决策简报（第三批）本轮未动。*
*修订：2026-09-26（三类未结项分诊执行轮·第二批——C-P12 变体隔离前置 + C-P11 回填）—— **前置改造**：`GLUE_REPLAY_VARIANT` 变体目录隔离落地（`aggregator._save_glue_result` 仅 replay_mode 生效、默认空不改现路径，A/B 各落 `_replay/variant_a|b/`；`verify_glue_metrics._replay_sample_inventory(variant=)` 参数化 + `_discover_replay_variants()`；单测 `tests/test_glue_replay_variant.py` 6 例，无变体目录时 R-C3/R-C6 输出逐字节不变）。**C-P11 回填**：开 `AGENT_SEMANTIC_GLUE_IN_REPLAY=true` 逐日 `--got-replay` 跑 0901/0902/0903/0904/0907/0908/0909/0910 共 8 日（真实 LLM 调用，先跑 0901 冒烟确认 status=ok 再批跑余 7 日），8 份产物均 `status=ok` 且 md5 两两互异，产物落 `{date}/_replay/agent_glue.json` 不污染生产归档；**R-C6 有效样本 0 天→ 8 天**（目标达成，旧 §4.1 占位态覆辙已避）。R-C6 仍 SKIP（需两版 prompt 各跑 8 天 = C-P12，待负责人文案）、R-C3 仍逐字节一致。C-P12 本体、C-P13 标定、决策简报（第三批）本轮未动。*
*修订：2026-09-26（拍板落地轮，决策简报七项裁决全部处置）—— **#1a** `DEFAULT_SECTOR_ROLE` 保持 mainline（零代码改动，backlog §7 #1 定性为已知并被接受；`portfolio_decision.py:46` 注释同步标已拍板）；**#3a** `signal_dates` 按日去重已实施（`persistence.py` 每类型每日最多 1 条，`signal_count_30d` 语义次数→天数；单测 2 例，`tests/test_cross_node_signals.py::TestMonitoring` 18 passed）；**#4b** 4 份测试污染产物移入 `data/got_daily_backup_20260926_1700/`（含 README 留档清单，md5 与 verification.md §2.2/§4.1 互证）；**#5a** `market_regime` 5 字段移出 R-B8 不变组（`verify_layer_b_consistency.py` 单独比对、按设计 SKIP 不计 FAIL）；**#6a** 不扩回放链路；**C-P13a/OPEN-C1a** 均等 C-P12 样本齐后同批标定。文档同步：§7 表 #1/#3/#4/#5/#6 标已拍板、§1.C C-P13 行、§3.3 OPEN-C1 行、§7.1 复审⑥缓办项销账；verification.md §4/§5.1/修订行同步。回归：cross_node 18 passed；R-C3 锚点复验逐字节一致（未触及 glue 链路）。待办不变：C-P12 两版 prompt 文案→各跑 8 天→解锁 C-P13/OPEN-C1 标定输入；R5 复测 10-11 后。*
*修订：2026-09-26（C-P12 本体执行轮——prompt A/B 双版回放 + M2×M3 矩阵）—— **前置改造**：`GLUE_PROMPT_VARIANT`（a/b，仅 replay 生效、未知值回退默认）+ `GLUE_MAX_TOKENS`（默认 16000=现行生产值）双 env 落 `catalyst_config.py`；`aggregator._build_glue_prompt` 加 `variant` 形参 + 变体文案分支（A=现行+澄清句，B=任务1禁 unknown+任务3全量归属低置信保留+禁止编造护栏）；`agent_glue.json` 增 `prompt_variant` 留痕（`schemas.py`，schema 增量不改形状）。**--compare**：`verify_glue_metrics.py` 新增按变体逐日盘点 M1′/M2/低置信占比/放弃事件 + A/B ΔM2 矩阵 + 目录尾缀一致性校验 + `--m3-audit` 分层抽样预审表（种子=42）。**跑批**：A/B 各回放 0901/02/03/04/07/08/09/10/14 共 9 日，均 `status=ok`、`prompt_variant` 正确、md5 互异。矩阵实测：A 均值 M2=35.5%/低置信 6.8%、B 均值 M2=46.3%/低置信 40.8%（印证 §2.6 M2↔M3 拉锯；ΔM2 非单调）。⚠️ 0902 B 版撞 16000 截断（S1_empty），临时 24000(A)/32000(B) 重跑，该日与其他日不对称、破坏单日对照同参，已在 §1.C 行与草案披露。新增 `tests/test_glue_prompt_variant.py`（变体文案选择 + 共用区块锁死 + replay 门控 + 生产忽略 env + 未知值回退）。**R-C6 对照矩阵完整**（两版各 9 天 ≥8），达标判读归负责人；`--date 20260910` R-C3 锚点 PASS、R-C6 按设计 SKIP（无曲线判读即 SKIP）。回归：test_node6_glue + prompt_variant + replay_variant + a6_wiring 46 passed。C-P13/OPEN-C1 标定输入已解锁，数值标定归负责人。*

*修订：2026-09-27（C-P12 事件级复核 + C-P13 架构调研登记）—— 事件级 A/B 对照表 `cp12_event_level_ab_20260926.md`（脚本 `.review_tmp/cp12_ab_event_table.py`，不入库）实测：A relation=336 / B=428，同事件同板块交集 168 / B 补挂 229 / A 有 B 无 104。**两项质量发现登记**：① **0902 A 版为退化重复循环**（191 条 relation 仅 28 命中事件，属生成/解码故障非 prompt 内容问题，该日应在 C-P13 标定中**整日作废**而非降权）；② **B 版存在真·过度归属幻觉**（0903 房贷→24 板含减肥药/短剧游戏、金价→短剧游戏）→ 现有 10 行分层预审样本抽不到高扇出病态事件、**M3_B 会被低估**，若终审需补「单事件 relation≥8 高扇出过采样」专项表。**架构结论与修正方案**：A/B 是同一生成架构在召回/精确单旋钮上的两端（§2.6 拉锯为结构性），外网论文（THEME/CoVe/CAD/CausalStock/FinRipple/LangExtract）一致指向**转向「接地式召回-验证」5 层管线**（检索接地候选有界化 + CAD 受约束生成 + CoVe 精筛 + 图谱衰减传播 + 校准置信度），红线 0.6 应标在校准后置信度上——详见 `cp13_grounding_pipeline_research_20260926.md`（待拍板）。§1.C C-P13 行同步追加复核注。本轮纯文档登记，零代码/行为变更。*

*修订：2026-09-28（非冻结项排期轮 · 第二批拍板 + 账本修正）—— **四项拍板登记**：§7 #2 `nga_mention` 结项（#2a 不接线维持预留）；§7 #8 P2-1 结项（#8a 不升级 list[dict]，长期口径，声明落三处：schemas/`_group_events_by_sector`/`_align_events_to_sectors`）；§5 B3 定方向（维持现状+口径标注，并更正旧「无消费者」过期记载——实有 3 处活消费）；§5 Phase 5c 拍板为本批主线（P1-1 需转正后 ≥10 交易日，预计 ~10-05 解锁）。**三处账本过期修正**：§1.D D-P3 → ✅ 已收口（双源已消解，`catalyst_config.py:159` 单源 + `archive.py:454` import）；§2 P1-4（OPEN-D2）→ 重判「闲置口径非待查」（G2 已改 ths_hot_sectors）；§3.3 OPEN-C3 → 更正为**永不触发死分支非恒真**（生产端从不写 persistence_regime），处置转决策简报。§2 统计同步（了结 9→10，归属 5→4）。同轮代码注记：`catalyst_config.py` D-P3 TODO 更正、B3/P2-1/OPEN-D2/#2a 四处口径注释——**均零行为变更**（注释/docstring/字段描述，不进任何计算路径）。*

*修订：2026-09-28（非冻结项排期轮 · 批 2–4 执行）—— **批 2（取证）**：`.review_tmp/sched28_forensics.py` 扫 48 归档日只读取证（mention_count 分布 / OPEN-C3 触发面 / `glue_consumed` 样本计数 / P2-3 截断抽查）；OPEN-C3 死分支三选一决策简报 `docs/got/decision_brief_openc3_20260928.md`（建议删死分支，待负责人拍板）；5c 样本实测 **6<10** 交易日→锁定批 4.2 DEFER。**批 3（观测落盘）**：P2-3/OPEN-D9 `raw_position_ratio` pre-clip 原值已落（schemas 新字段 + `_assess_risk` 返回体，单测 `TestRawPositionRatio` 3 绿）；D-P1 divergent 分位落盘→改判随 A6 退役消解（零代码，避免造新死代码）；A-P0-5 核实已落地（`tracking_date < today`，幂等静态检查 A4 PASS 佐证）。**批 4（Phase 5c 行为变更）**：4.1 W2/W1 卖出来源已落（`_allocate` Step 1.5 + W1 回补抑制，`GOT_SELL_SOURCE_ENABLED` 默认关，宽限走 `sector_drift_grace`）+ 单测 `test_sell_source_over_limit.py` 5 绿；4.5 zip 金丝雀已落；4.2 DEFER（样本 6<10）/ 4.3 验证性无代码 / 4.4 数值判定归负责人。**回归**：got/portfolio/sell_source/winrate/glue 域 421 passed；5 例失败均判环境/既有（3×`exchange-calendars` 未装→交易日检查禁用、2×node6_glue 批量跑跨用例全局态污染但隔离跑均绿）；R-C3 十锚点逐位一致 PASS（glue 口径未触）；幂等静态形状 A1–A6 全 PASS（R1/R3/R4/R6 需实跑双快照 SKIP、R2/R5 为数据态预存 FAIL，均非本批代码所动）。验收红线判读归负责人。*

*修订：2026-09-28（批 4.1 CodeReview 后修复①②③）—— 三视角评审实证三项计算缺陷并修复：①Critical 重复卖单（Step 1.5 候选未排除 Step 1 已 sell/reduce 标的且取原始股数 → 同一 symbol 二次开卖 + proceeds 虚增，双向污染 enabled 与 shadow 读数）→ Step 1 维护 `remaining_qty` 真相；②零股负股数（`max(100,min(…))` 对 <100 股抬回一手）→ 去 max 改整笔清仓；③W1 抑制被整手尾差击穿（`position_gap>0` 抢先于 `elif`，实测同轮 sell+buy 并存）→ `over_limit_forced` 提为前置短路。单测 7→**11 例**（新增重复削减/reduce 余量/零股/取整超配 4 边界），关联回归 48+11 全绿。未修登记：Warning④ `.env.example` 开关区未录入、Warning⑤ W3 聚合口径削 `accounts[0]`（标为 enabled 转正硬前置）；建议项（`__init__` 初始化影子态/金丝雀补测/字段改名）及「R-B8 移出组」表述校准（校验脚本按显式字段清单取数，新字段本不在清单内）归负责人。**修复前影子读数不可作标定输入**。*

*修订：2026-09-28（批 4.1 设计修正·默认关→真影子）—— 负责人指出「影子开关关了不跑，写它干啥」：初版 `GOT_SELL_SOURCE_ENABLED` 默认 OFF 使 Step 1.5 整段 `if` 不进，等于**零观察零作用**，与仓内 `_SHADOW` 惯例（跑但不生效，如 `AGENT_SEMANTIC_GLUE_SHADOW`）不符，属写了不跑的死分支。→ 重构为**三态**：新增 `GOT_SELL_SOURCE_SHADOW`（默认开）每日跑减仓检测、将「本会削谁/多少/是否撞家族宽限」落新增观测字段 `PortfolioDecision.sell_source_shadow`，**但不写 allocation、不改 `sell_proceeds`/`over_limit_forced`→ 决策逐字节零改动**；`GOT_SELL_SOURCE_ENABLED`（默认关）作为后续「转正」才开的生效开关。新增字段按 raw_position_ratio/#5a 先例标注移出 R-B8/幂等不变组。单测扩至 **7 例**（生效 3 + 影子 2 + 全关 1 + 默认影子 1）全绿；`test_phase2_audit_fixes.py`+`test_portfolio_decision_lot_rejection.py` 27 绿（含构造完整 decision 的路径，验证新字段接线无碍）。*

*修订：2026-10-10（口径不一致收口轮，零代码行为变更）—— 核实【计划】`ambush_split_plan.md` 时发现同一文件两份状态头互相矛盾（文首 v3「主体已实施」vs 内嵌 v3.5「设计收口，待实施」），且与 `INDEX.md` / `got/README.md` 不同步。逐条代码实测后：① 该计划 v3.5 节状态头改写为「S2–S5 已实施（含代码位置与埋点实测读数）+ 两处从未落地」；② 本清单新增 **§1.G** 接住这两条尾巴（存量 NUL 幽灵行清理＝真·待实施低优先；`wave_days` 回填＝建议改判不做，旧回填值本不得进样本）；③ 【计划】另发现的两处口径假象一并销：`calibrate_wave_coeff.py` 属「在库等 40 交易日」而非「未写」；④ `sector_analysis.py` 模块头注释（`:58-60`）与 `decide_wave_days` docstring 对从未创建的 `scripts/backfill_wave_days.py` 的死引用注释已订正（纯注释）；`INDEX.md` / `got/README.md` 同行同步。本轮未动任何判定逻辑、未改开关值。*

*修订：2026-10-10（文档治理整理轮，零代码/零行为变更）—— 本清单自身只改三处：① §8 新增 #9（文档目录漂移、已结）与 #10（影子线判据无人登记、已结）两行；② 八份完结过程稿移入 [`archive/`](archive/) 后，本文件内引用它们的地方改为 `archive/` 路径（含 [`decision_brief_20260926.md`](archive/decision_brief_20260926.md)、[`cp13_phase2_closeout_20260928.md`](archive/cp13_phase2_closeout_20260928.md) 等）；③ 顶层新增「文档治理规范」入 [`docs/AGENTS.md`](../AGENTS.md)，其中**影子线必登判据**直接约后新闸门的登记义务。另：本清单 §5 各行提及的 `.review_tmp/` 取证脚本与 [`archive/ULTRA_REVIEW_20260928_batch5.md`](archive/ULTRA_REVIEW_20260928_batch5.md)（原根目录）位置已同步。*

*修订：2026-10-10（本批结项同步轮，commit `70e4748`）—— 三张表行内状态修正，防按旧状态重复开工：**§1.G**「存量 NUL 幽灵行清理」→ ✅ 已实施（95 脏行全清：46 组合删行 / 2 组合改名 `880856 定增股`·`880823 微盘股`，复查 0 脏行，备份 `data/stock_analysis.db.bak_nul_20261010`；写入侧 `strip('\x00')` 保持防复发）；**§1.H** B「拦单留痕未落盘」→ ✅ 已实施（`shadow_bear_gate.json` 逐单留痕 + 归档渲染 + [`verification.md`](verification.md) 判据登记，同批修汇总自引用 bug），①行与表头注同步标注；**§1.I** WI-P-1/2/3 → ✅ 已实施（守卫测试 + schema 观测字段），WI-P-4 维持「待开工」（`.env` 尚无 `GOT_TRADABILITY_GATE`）。本批另落：OPEN-C3 二次更正（不删分支，简报文首加更正头，遗留 `short_term_reversal` 是否接入决策面归 §3.3 待拍板）；随批三小改：`catalyst_calendar.py` 锚定词守卫（T5 对齐 `anchor_keywords` 过滤）、`catalyst_config.py` 英伟达财报锚定词、`orchestrator.py` `logger.error`→`logger.exception`。*

*修订：2026-10-11（GATE-1 影子开工 + P1-1 取证批，计划 `gate1-shadow-p1-1-recalib`）—— **§1.I WI-P-4**「待开工」→ ✅ 已实施：`.env` 置 `GOT_TRADABILITY_GATE=shadow`（dotenv 回读验证）、`.env.example` 开关区登记三态+降级红线、判据节落 [`verification.md`](verification.md)「GATE-1 tradability 影子留痕」（转正门槛 ≥10 交易日 / quote_unavailable<10% / 无误拦截实证，数值归负责人）；`tests/test_gate1_tradability_wiring.py` 26 用例全过 + shadow smoke 通过，零生产代码改动。剩余：下一交易日生产归档确认 `tradability_shadow.mode=="shadow"`（无卖单日 null 属正常）。**同批 P1-1 取证**：新建只读脚本 `scripts/calibrate_sector_thresholds.py` 产 `reports/sector_threshold_recibr_20261011.md`+`.json`（不入库）——POST 期（glue 后 11 日）锚全复现（n=271/p50=55.0/share≥50=63.1%），`aggregator.py` 双阈值 50/40 数值未动；读数：名额代表口径 0/11 绑定日 ⇒ 50 线为绑定约束；flip50 通道归因口径仅 6 条（68 为未过滤全量口径）；40 线两期 share 持平 ⇒ 证据倾向不动。**数值改动归负责人拍板后另批实施**。

*修订：2026-10-11（GOT 项目架构审查轮，只读取证零代码改动；产物 [`reports/got_audit_20261011.md`](../../reports/got_audit_20261011.md)，取证脚本 `.review_tmp/repro_f1_snapshot.py`+`audit_archive_scan.py` 不入库）—— 六归档日（0928–1010）+ 架构静态审查，新挂号七处、复核旧账零漂移：**§1.A** 新增 F-1 候选池快照废数据（dict/对象口径 mismatch，单测同病掩盖）；**§1.J** 新节收编 R-B 断路三新条（`industry_top` / `confidence_multiplier` / `sentiment_dispersion` 决策面零消费）+ 半断一条（`cross_node_signals` 整组仅观测）；**§7** 新增 #13（F-1 修法口径）/ #14（regime 钉死新形态：transition 夹层交替绕过 §7.1 迟滞豁免，dwell 至 1009=17）；**§7.1** 尾加增量证据块（含影响面更正：bear 闸门不受抑制——其只认 Node 1 自产 regime）；**§8** 新增 #12（20261010 孤儿归档 + `date.today()` 双写入点定性）/ #13（排期批 4/5 影子五线无判据，§8 #10 同谱系）/ #14（`GOT_A6_ENABLED` 缺 `.env.example` 登记）。复核结论：funnel_stats 3a 已提交（5a4f29f）但生产基线实测 0 天、待 ≥1013 首验；OPEN-C3 / D-P12 / P1-4 / §8 #11 账实一致；「1009 无 buy_budget 键」与「decision_path_hint 顶层恒 null」均为口径注记非缺陷。**同轮复核更正批 5 Critical #1 作废注记**：断窗（合入 `3d71945` 09-28 18:23 → 修复落工作树）内无归档落入，0928/0929 归档实测含非空 3b/4b 影子字段（真跑产物可用，详见 §5 轮批 5 注记更正块）。另：repro 脚本残留的 `data/got_daily/20261011/` 空壳目录（0 文件）已 `rmdir` 清理，归档序列无断点。*

*修订（2026-10-12，全流程实跑读数订正 + 三项新挂号，零生产代码改动；本文档顶部的 10-11 审查轮未提交改动一并收录）*——10-12 盘中全流程（09:49→10:06）是本批闸门/影子线的首个完整归档日，据此把三处账本与实态对齐：**§1.H**——「工作流 B 拦单留痕」由 ✅ 已实施**改判真·待实施**（当日日志 10:02 命中 1 单 / 10:06 命中 0 单，`shadow_bear_gate.json` 零产物；`portfolio_decision.py:4027` 每轮重置 + `:4306` 仅命中时组装 + `:3492` `or None` 不写 ⇒ 多轮场景下留痕必丢；B 的唯一验收指标依旧算不出）；**§1.A** F-1 补硬证据（`candidate_pool.json` 今日 `universe_size=61` + **61 行全空**、3 只真实 finalists 也全标 `is_finalist=false`）；**§9 新增 #7**——批次 B antibias 的转正判据无「有样本」前提（无买入/持有标的时 `_collect_actionable_sectors` 返空、零产物零告警，与 R2「把市场事件当验收条件」同谱系）。同时起算日订正已回写 [`verification.md`](verification.md) 顶部新增 10-12 节（三闸门 MEG 2 / FTS 1 / FXG 1、GATE-1 首日、**D-3 基线起算日 = 2026-10-12**、`akshare_*` 计数=0 验收通过），[`got/README.md`](README.md) 三行同步（其中第 8 行原记「竞品补强 A–G 零落地、四文件均不存在」为 10-11 下午已过期未同步，已按实态改为一期已实施）。另记一条流程隐患供负责人裁决（不属代码缺陷故不入上表）：**本次 P0 能进主干，是因为批次 A–F 的 9 个新测试无一个执行真实 prompt 拼装（全部 mock 在 `_call_llm` 之外）**，而「影子先行零决策影响」的断言缺一个端到实跑做卡——本次 `EVENT_EXTRACTION_PROMPT.format()` 在 `GOT_NEWS_EVIDENCE_GATING` 缺省关时也崩（崩在模板解析而非分支内容），恰好说明 off 态断言未经真实路径验证。修法方向：把「合入含 prompt/schema 变更的批次后至少跑一次 `--got` 全流程」列为硬前置（归入 docs/AGENTS.md 还是归验收脚本，由负责人定）。本批修复见 commit `e691fac`；取证脚本 `.review_tmp/read_20261012.py` + `scan_prompt_braces.py`（只读、不入库）。*

*修订（2026-10-12，A1 裁决首批：§1.G `wave_days` 回填作废）*——负责人对「1.G v3.5 未落地尾巴」给出裁决：**`wave_days` 历史回填不做，按作废处理**。依据与本清单原判定一致（旧逻辑产物不得进校准样本 + 回填无使用方），本项**从待实施面正式移出、不再排期**；同批把 §1.G 表头「两项从未落地」改为历史性描述（① NUL 清理已于 10-10 实施、② 回填于今日作废），并同步该计划两处原文（§3.2 第 3 条加作废注记、v3.5 状态头的「两处从未落地」整条改为已全部收口）与 [`got/README.md`](README.md) 第 3 行「残留两项未落地」旧说法。⇒ **v3.5 波次化计划无待实施项**，只剩 S5 校准等埋点满足 40 个交易日（属 [`verification.md`](verification.md) 那类等时间窗）。A1 其余条目待逐条拍板；其中 **#2（`GOT_A6_ENABLED` 登记）在实施前发现更严问题**——配置注释声称的两条 A6 回滚路径均不成立（设 false 直报 RuntimeError、SHADOW 只改日志不拦消费，[`aggregator.py:259`](../../src/got/nodes/aggregator.py) / `:1432` / `:1661`），且规则三件套已随 A6 阶段 2 退役 ⇒ 已无「影子期行为」可回，待负责人选「改注释承认不可回滚」或「重建退路」。

*修订（2026-10-12，A1 #2 落地：负责人选 A——承认 A6 不可运行期回滚）*——零行为变更，只把谎言改成真话并上锁：**§4.3 整节重写**（原三态表逐行对照实装，并仍保留在案供追溯）、**§8 #14 改已实施**（`.env.example` 实际缺的不止 A6 一个键，`AGENT_SEMANTIC_GLUE_ENABLED/_SHADOW/_IN_REPLAY` 从未在册，已整块补登且全为注释行）、**§8 新增 #15** 记下本次发现的四处同文矛盾（`catalyst_config.py:207`/`:220`、本节旧表、`test_a6_wiring.py::TestC3` docstring）。代码侧只改注释（`catalyst_config.py` 两处）；测试侧除更正 C3 docstring 外，新增 `tests/test_aggregator_run_smoke.py::test_run_rejects_a6_disabled`（run() 级 `pytest.raises` 钉住“false 即 raise”，谁静默拆掉守卫就必须先改本用例）。回归：test_aggregator_run_smoke + test_a6_wiring = 11 passed。**选 B（拆 raise 重建退路）已否决**：规则三件套不在，退路通向的是中性垫底态，等于推翻 09-26 裁决；日后若确需热回滚，前置条件是先重建规则侧兜底（属持仓/评分大改范畴）。

*修订（2026-10-12，A1 #3 落地：`mature_reduce_shadow` 三态定稿 = 持仓文档 WI-P-6）*——按推荐方案实施：该盘点字段原为裸 list，`[]` 同时对应「无账户/无持仓/有持仓但无到期标的」三种语义，使 10-09/10-10 的零命中读数无法归因（与同日发现的 antibias 零产物同谱系）。现改为自描述 dict `{hits, holdings_seen, skipped_reason}`，并把三态定稿写进 [`verification.md`](verification.md) 影子五线表（含「旧归档不得与新 dict 对拍」的形状声明）。纯观测、零决策改动；grep 确认该字段无渲染/决策消费者（仅 `schemas.py` 声明 + 落盘），故可改形而不需双写兼容。**按负责人要求已接线到持仓文档**：[`plans/持仓模块重构_待分析与待实施清单_20261010.md`](plans/%E6%8C%81%E4%BB%93%E6%A8%A1%E5%9D%97%E9%87%8D%E6%9E%84_%E5%BE%85%E5%88%86%E6%9E%90%E4%B8%8E%E5%BE%85%E5%AE%9E%E6%96%BD%E6%B8%85%E5%8D%95_20261010.md) 新增 **WI-P-6**（已实施）与 **§六「大改返工钩子」表**——列明该三态依赖 `accounts[0].positions` 形状与 `14<day≤30` 窗口，§二.1（真相源）/§二.3（退出分层）/§二.4（T-2 归属）任一落地都必须同步重做它，连带入 WI-P-2/3 观测字段与 T-1 no-op 规则。§二.3 条目亦加了反向指针；同时修正了因本批代码行移而漂移的 §五 复现锚点行号。新增守卫 `tests/test_mature_reduce_shadow_probe.py` 5 例（含真读数前置与 schema 形状）；回归：mature_reduce + trailing_stop + phase2_audit_fixes = 41 passed。

*修订（2026-10-12，A1 #4 落地：影子五线转正门槛分两侧定稿）*——“影子线必登判据”的第四要素（转正门槛）补齐，按负责人裁决拆两侧：**3b `risk_override_shadow` 定门槛**（有效样本日≥10 + 11 类冲突分层抽查一致率≥80% + 零条误判 `veto_buy`；测法与“不得拿与 `contradictions[]` 差异 0 当判据”均写入 [`verification.md`](verification.md) 五线节）——**本批实测取证：该线自 0928 上线至今仅 6 个有效样本日，且 `conflict_type` 只出现过 2 种值（全为“降级输入”系），故门槛明写不足类需合成上下文补测，避免拿 2/11 类的样本当全量达标**。**其余四条全部冻结**（`sell_source` / `exposure_enforce` / `signal_size` / `mature_reduce`）：均属持仓/卖出侧，样本前提卡在 §3.1 W3 口径、conf_w/ECE 未校准、空仓日无买入分配、T-2 标签断供——去留归持仓文档新增的 **WI-P-7**（大改时逐条判留/改/删，裁决前不得开对应 enabled 开关），§1.I 已同步挂号。零代码改动；更新面：verification 五线表逐行标注 + 10-12 实跑节、本文 §5 Phase 3b / §1.I / §8 #13（该挂号项四要素至此齐，可销号）、`got/README.md` 第 4d/5 行。

*修订（2026-10-14，“缺回放对 / 两跑快照”四项集中结案轮，零代码改动）*——**R1 / R3 / R-C7 / R-B3 / R-B8 / R-B9** 六项一次落笔，本文与 [`verification.md`](verification.md) 同步。本行只挂号、不抽开新 WI：

- **R1 / R3**（同日两跑幂等）→ **✅ 结案**：当日 A 股午休窗口 11:30-13:00 内 (11:32→→12:02) 完成一次真正的同条件双跑（两跑均 `bar_complete=False`），`node4_events.peak 19→19` / `node4_raw_news.peak 47→47` 完全不变、`node4_events` 共有 1774 条老事件零漂移、`node4_raw_news` 仅 2 条漂移且都正确触发跨日守卫 ⇒ **幂等未坏**；脚本机械 FAIL 读数属两跑之间新闻源动态推进。**R4 / R5 首次给出 PASS**（分别印证 A-P0-1 “按日推进”与本文§7 裁决 #3a“按日去重”均真生效）。取证日志：`.review_tmp/_r13_run1.log` / `_r13_run2.log` / `_r13_verify.txt` / `_r13_dbdiff.txt` + 一次性只读脚本 `_r13_dbdiff.py`。
- **R-C7**（C 层零行为变更验收）→ **✅ 已由 C3 行为面单测替代结案**：`tests/test_a6_wiring.py::TestC3ShadowPeriodEquivalence` 锁定 A6=false 与影子期基线逐字段一致。CHANGELOG 205 行附近与本项 §3.5 已记替代关系，本行仅为挂号同步。
- **R-B3 / R-B8 / R-B9**（B 层一致性）→ **✅ 依 §7 裁决 #6a 直接结案**：工器不覆 Node 2 属设计边界、非回归；零行为侧语义保护由 §5.1 防误修清单 + 单测承接，行为侧自然留痕在生产归档。§1.F.a 尾行与本文 §7 #6 行同步标注「本项已结」。
- **R-C6** 同日判读结案：矩阵产出 + 负责人判读完成（保 A 版为默认 prompt + 结论转 C-P13 接地式架构修正）——三条同方向证据：① 曲线非单调属真信号（不只看均值），② B 版有真·过度归属幻觉（分层预审实际 M3_B > 20%），③ 0902 A 版属生成故障已整日作废。零 prompt 默认变更、零代码变更，现行 A 版即默认。与【§3】M2/M4-a 行（同日裁决随 C-P13 休眠）同方向。

本轮**零生产代码变更、零 schema 变动**，`verify_layer_b_consistency.py` 不再重跑（B 层三项已转人工归档留痕口径）。详见 [`verification.md`](verification.md) §4/§5.2.1 与本文修订末尾本行。

*修订（2026-10-14，§1.J 数据流断路四条分侧处置落地 + 两处事实订正，零代码改动）*——负责人对 §1.J 四条给出**分侧**裁决，取代原「接线 vs 删除 vs 口径标注、四条整体结项」的打包口径：**二 `confidence_multiplier` → 删除**（登记为真·待实施，改动面已钉到 §1.J 行内（**计数已全量复核**：原写「11 个夹具」系 grep 25 行上限截断所得，实际 **14 个测试文件 / 17 处**，含一处 dict 形态、一处属性赋值、一处专测 `0.0` 降级语义的用例需改写断言）：schemas 必填字段 + `capital_analysis` 七处 + **14 个测试文件 / 17 处** + `CLAUDE.md:303`/`architecture.md:331` 两处文档；归档读侧经核为 Pydantic 缺省 `extra='ignore'` 不炸，形状变更按 #5a 先例标 SKIP 不计 FAIL；保留 `single_dimension`）；**三 `sentiment_dispersion` → 先合并**（并入 §3.1 OPEN-2 同段死支路，同一函数三个出口一并裁，接线前置写明「须拆 `0.0` 的二义性」）；**一 `industry_top` / 四 `cross_node_signals` → 待分析实施**（新登 §7 #15 / #16（紧接 #14，§7 原无 #15——文档层缺陷表的 #15 属 §8 不冲突），先出分析稿不直接接线）。同轮两处事实订正：① `cross_node_signals`「11 类信号」改为 **4 类**（11 类属 Phase 3b 冲突分类，串行误记）；② 三条「消费仅生产者自身」补上 GATE-2 `calibrate_optimal_stop.py:116` 的名义收录（被 `state` 判据过滤、实质零贡献）。新落实证（全为只读复算）：`industry_top` 54 日零缺失但 state 恒 neutral、`confidence_multiplier` 因 `effective_total=1` 退化为二值常量（今日 1.0 + `single_dimension=True`）、`sentiment_dispersion` 46 日全落 0.087–0.104 且判据线 0.35 从未逼近、`cross_node_signals` 54 日触发分布 `range_reversal 18 / 其余 0`（今日 0 条）并确认与 §7 #14 regime 钉死为**串联**关系。本轮**零生产代码变更、零开关变动**，删除类工作仅挂号未开工。

*修订（2026-10-14，§1.J 二 `confidence_multiplier` 实施完毕：字段删除 + 两处登记预警被实测证伪）*——本轮含生产代码改动，但**零决策面变更**（该字段本无决策消费者）。落地面：`schemas.py` 删字段（原位留「为何不得复活」注记，防下一轮又当有用字段加回来）＋ `capital_analysis.py` 七处（日志/两处构造/计算体/prompt 文案/mock）**＋ `EXEMPT_DIMENSIONS` 连带删除**（唯一用途即被删字段的分母，属 §9 死代码谱系）＋ **14 个测试文件 / 17 处**（一次性脚本 `.review_tmp/drop_conf_mult_tests.py`，独占行整行删、折行续行只删片段，保留原文件换行/BOM；`tests/` 内残留引用 = 0）＋ `CLAUDE.md` Node 3 输出表与 [`architecture.md`](architecture.md) §4.1 两处口径（后者以订正注形式写明 0831 快照的「有效维度=2」已变 1、字段已删）。**两处登记时的保守预警经实测不成立，已就地更正**：① 原写「`test_node3_multiday` 的 `0.0` 用例需改写断言」——实做发现该例断言 `_check_accumulation_gate` 的 `strength=="missing"`，真相源是 `status`，**只删 kwarg 即可**；② 原写「删字段需在验器里标按设计 SKIP」——`verify_layer_b_consistency._collect_state_fields` 按显式字段清单只取 unified/sector/portfolio，**从不读 capital.json**，无需 SKIP 标注。**新发现两处**（均一并修）：`EXEMPT_DIMENSIONS` 死常量；Node 3 降级 prompt 里「置信度 …%。若置信度≤50%…」为**结构性假约束**（走到该分支时恒 100%，sector_flow 不可用已在 `status=failed` 提前返回），已改为不带假百分比的限定措辞。**验收读数**：全量 54 份历史 `capital.json` 逐个加载通过、`model_dump()` 不含该键（`.review_tmp/_conf_mult_probe.py`）；R-C3 十锚点 `--date 20260910` PASS 逐位一致（1/2 PASS | 0 FAIL | 1 SKIP）；回归：14 个被改测试文件 **230 passed**，got/capital/sentiment 域（`-k "node or got or portfolio or ambush or capital or sentiment"`）**448 passed / 0 failed**（3836 deselected；需 `--ignore=tests/test_discord_platform.py`，其 `nacl` 依赖缺失为预存环境问题、backlog §4.1 已记，与本改无关；另需带 `-s`——本仓该域会让 pytest 捕获层报 `I/O operation on closed file` 而丢掉 summary，不带 `-s` 时只看到「collected 2313 items」而无通过数）。`.env`/`.env.example` 无该键、无需登记。**另记一条流程事故（不属代码缺陷）**：本轮 §1.J 回写与本文修订行在未提交期间，被并行会话的 commit `3803b6a`（bear gate 留痕修复）一并带走 —— 内容无损但提交归属交织，按仓内「交织文件合并策略」仅登记不做事后历史修正（不改写已推送历史）。（注：该实施面已于同日治理前落 commit `90d3a02`。）

*修订（2026-10-14，文档治理轮，零代码行为变更）*——**仓库根目录 GOT 文档清零**（§8 #9 同谱系复发项一次清账）：① `GOT_项目架构审查_PLAN.md`（untracked，10-11 审查已执行、发现全入本账）完结归档 [`archive/架构审查计划_20261011.md`](archive/%E6%9E%B6%E6%9E%84%E5%AE%A1%E6%9F%A5%E8%AE%A1%E5%88%92_20261011.md)（archive README 一之补②登记）；② `GOT_问题分析_PLAN.md`（untracked，现行分析，供 §7 #14/#15/#16）改名入库 [`plans/regime与数据流断路_文献对照分析_20261011.md`](plans/regime%E4%B8%8E%E6%95%B0%E6%8D%AE%E6%B5%81%E6%96%AD%E8%B7%AF_%E6%96%87%E7%8C%AE%E5%AF%B9%E7%85%A7%E5%88%86%E6%9E%90_20261011.md)并加状态头，本文 §1.J 二行与 §7 #14–#16 引用同步改指；③ `外网对标实施_PLAN.md`（已入库但违反「计划单一落点」）改名移入 [`plans/外网对标实施计划_20261011.md`](plans/%E5%A4%96%E7%BD%91%E5%AF%B9%E6%A0%87%E5%AE%9E%E6%96%BD%E8%AE%A1%E5%88%92_20261011.md)，[`verification.md`](verification.md) 10-11 补登节引用同步改指。同轮：§7 #13 尾注 CHANGELOG「扫三份产物」订正销账（CHANGELOG:50 已于 10-14 批次就地改写）；`scripts/calibrate_sector_thresholds.py`（10-11 P1-1 取证脚本，属 §8 #6 同谱系未入库）本次入库，`scripts/update_portfolio.py` 经核为硬编码 688689 一次性手工记账脚本（已执行完毕）移 `.review_tmp/` 不入库；持仓重构文档 §一现状盘点加 10-14 覆写注记（GATE-1 首日确认/四条 shadow 冻结/3b 定门槛/mature_reduce 三态改形）；[`docs/INDEX.md`](../INDEX.md) 二区 plans 八→十一行并同步四处过期状态描述。不动任何判定逻辑与开关值。
*修订（2026-10-15，三问架构裁决 Phase A 落账，零代码改动）*——裁决原始稿归档 [`plans/GOT三问架构裁决_20261014.md`](plans/GOT%E4%B8%89%E9%97%AE%E6%9E%B6%E6%9E%84%E8%A3%81%E5%86%B3_20261014.md)（含行号复核勘误表 6 条，2026-10-15 工作树实测：D4 合并 `stock_screener.py:2244-2266`、候选源函数实名 `_collect_sector_candidates`（aggregator.py:830，非 `_build_sector_intel`）、glue 词表 `:1614`/override `:1645`、veto_buy 消费块 `portfolio_decision.py:4944-4971`、`_detect_contradictions` docstring 声称 6 类实装 5 类（第 6 类 glue 矛盾无 append 路径）、`GOT_DISAGREEMENT_*`/`GOT_SELL_SOURCE_*`/`GOT_MARKET_THEME_*` 为消费点内联 getenv 不在 catalyst_config.py）。登记四处：§1.H 表尾 row（非 bear 合并排序裁决 = regime×lane 预算路由，不做单尺重排；f() 绑前向超额校准源后落码，挂 Phase D，win_rate 收口判据 n≈78 ±10pp @ p=0.28 待定标）；§7 #16 追加裁决落点（三路并列进决策编排层 + `blocked_by_regime_pin` trace）与新增 **#17**（埋伏 per-lane validation，影子先行，挂 Phase F）；§1.I 新增两行（决策编排层 v0 挂 Phase C / agent 化可选项挂号不实施）。持仓文档同步新增 §七 交叉引用节。裁决语义后续引用一律以归档稿为准（根目录 `_PLAN.md` 为实施计划，顶部已加注记）。
*修订（2026-10-15，文档收尾轮：退日历连续通过登记 + 4b 判据补登 + 实施计划入 plans/，零代码改动）*——三项：① **个股级退日历连续通过登记**：10-08 节验收行补记实测读数 10-13 = 0/62、10-14 = 0/13（事件总数/akshare_* 计数），连续两交易日通过、无旁路复活；10-12 节表格行尾同步标注。② **4b 市场结构影子判据补登**（「影子线必登判据」条款漏登，同 §8 #10 谱系）：[verification.md](verification.md) 新增 2026-10-15 节——开关 GOT_MARKET_THEME_SHADOW=1 / GOT_MARKET_THEME_ENABLED=0（消费点内联 getenv，aggregator.py:441-442 / orchestrator.py:177-178）、产物 `market_theme_shadow`(schemas.py:1062)/`market_theme`(:1069)、判据面三条（影子日 present / ENABLED=0 下真值恒 null / source 可溯）、转正门槛未定归负责人；实测锚点：非空可数日 **8 天（0928→1014）** 全部 status=ok、真值全 null 无违约。③ **实施计划落点治理**：三问裁决实施计划原放仓库根（239 行，Phase A–F 进度追踪体）违反「根目录不得存 PLAN」条款，`git mv` 入 [`plans/GOT三问架构裁决_实施计划_20261015.md`](plans/GOT%E4%B8%89%E9%97%AE%E6%9E%B6%E6%9E%84%E8%A3%81%E5%86%B3_%E5%AE%9E%E6%96%BD%E8%AE%A1%E5%88%92_20261015.md) 并加状态头；与本文件三处引用（§1.H row / §7 #17 行 / 合并排序 row）及持仓文档 §七、归档稿出处头同批改指；[INDEX.md](../INDEX.md) plans 表（十一份→十三份：本计划 + 归档稿均计行，与目录实存 13 份 .md 对齐）与 [got/README.md](README.md) 行 10 同步登记。另：§9 #7 antibias 复核——产物侧 `{skipped_reason: no_actionable_target}` 落行**仍未实施**（全仓零命中），原行「修法=」措辞维持正确，verification.md B 行加采样口径注记（补码前空仓日「文件缺失=无样本日不计」成立）。
*修订（2026-10-15，裁决轮：13 项非三问全量拍板，A-2 两开关翻 true 为本轮唯一生产改动）*——逐项：**§7 #14** 拍 ④ jump penalty λ（结构性删除确认层，`s_t = argmin_s[|regime_score−θ_s| + λ·1{s≠s_{t-1}}]`，θ 用 EMA 基线冷启动、λ 网格 {0.3,0.5,1.0,2.0}×σ 回放 0910–1009 标定，情形 1/3、pinned_days、迟滞豁免整层退役，dwell 保留纯观测，回滚键 `GOT_REGIME_JUMP_PENALTY`；实证动机：raw bear 0928–1014 连续 9 日而 confirmed 拖至 1015 切、滞后期间仓位按 transition 0.6 跑偏松 20% 且 ×0.8 惩罚与 range_reversal 全程熄灭；实施纪律：λ 标定回放→影子 5 交易日→切默认，不动历史归档，离线模拟对照现行 1015 切/1 次 vs λ=0.5→0928 切/2 次 vs λ=2.0→0 次永不切换须回放复现）；**§1.H A-2** 两开关全翻 true（`catalyst_config.py:181,187` + `.env.example:889,892` 同步，PMI 扇出 1→5 板块/CPI 0→6 板块实测增益，与 glue L3 relations 互补不重复；转正判据题材类零事件率<30% + still_missed 降≥50% 连续≥10 交易日，已登 verification.md 2026-10-15 节；定向回归 conda/.venv 双跑 12+79 passed）；**E1 verdict 归一化** 拍 A 案关键词映射+抽样复核（零生产改动，判据已登 verification.md）；**OPEN-C3 ② range_reversal** 维持观测面，等 #14/#16 落地后一并裁路由；**§3.1 OPEN-2** 出分析稿（三出口+0.0 三义拆态）；**5c 4.2 P1-1** 现在开工（样本窗自 0917 起算 glue_consumed=true 归档日）；**§7 #15** 批准出分析稿（不直接接线，落点=Node 6 续航重叠率）；**§7 #16** hint A/B 等 E1 攒读数（避免与 T3 路由影子互相污染）；**§7 #12** 排期实施（WI 四项不变）；**4b 转正门槛** 拍 A 简单门槛（≥10 有效日 present + ok率≥90% + 真值违约 0 → ENABLED 试运行，已登 verification.md:146）；**§8 #1** 拍 meta 记次（下游零改动，分目录方案否决）；**3b** 拍 D-3 满后连设计一起拍（基线起算 10-12，约 10-27 满 10 日）；**Phase 6-0** 只读取证批（四接口可行性探测，不开影子期不排实施）。遗留：backlog §9 #7 竞品批次 B antibias 判据补前提未裁决（结构性无样本问题），下轮补问。 **〔同日第二批（并行实施轮，5 子任务并发）：§7 #15 industry_top 分析稿已出**（[`plans/industry_top行业视角分析稿_20261015.md`](plans/industry_top%E8%A1%8C%E4%B8%9A%E8%A7%86%E8%A7%92%E5%88%86%E6%9E%90%E7%A8%BF_20261015.md)——56 归档日 46 日有值，重叠率精确 6.3%/子串 12.6%，建议阈值 ≥20%、影子形态 GOT_INDUSTRY_CROSS_SHADOW、GATE-2 名义扫描建议摘除，接线 WI 归负责人）；**§7 #12 WI 代码侧三小项实施**（family_embed V2 两-term 打分+语义兜底 bypass 缺省关、网格脚本就绪；⚠ S=0.48/M=0.03 系伪 cosine 占位数非标定结论，真实标定待 shadow ≥5 交易日；盲区候选集报告差集={华为生态,前沿科技} 推荐 FALLBACK 收缩，3 个新 env 键属超范围项待负责人确认；详见 verification.md 补登 #3 与 :477 注记）；**§8 #1 meta 记次已实施**（archive.py `runs` 数组 run_seq/phase/allocation_summary/position_ratio，原子写，现有字段全保留，观测性元数据无开关，test_archive_run_counter 10 例）；**Phase 6-0 只读探测已实施并跑通**（F3 五档买量可用/F4 分时分钟K 可用/F5 集合竞价待交易日补测/W1 调度可行，OPEN-I2/I3 解决，结论落 plans/Phase6-0_盘中数据地基探测_20261015.md）；**回归**：本批改动面定向测试 conda 63（family_embed+archive_run_counter+node6_regime+optimal_stop）+38（node6_glue+sell_source）+26（archive -k）全绿，缺省 gate 语义（low_score/ambiguous/ok 三态）复核 3/3 OK；全量套件因本地会话 stdout 损坏（pytest capture ValueError）未能在本会话复现；`-p no:capture` 收集取证证实崩溃系 capture 机制伴生、非测试问题——conda 全量收集 4322 项 0 collection errors，.venv 收集 16 errors 以 python-multipart 缺失为主（存量环境项，与本批无关），全量明细待下个干净会话补跑。E1 复核+两口径拍板、P1-1 取证、OPEN-2 分析稿三件落账见各行注记〕
*修订（2026-10-15，#14 ④ regime jump penalty 影子先行实施）*——backlog §7 #14 行内补「已实施」注记；verification.md 新增「2026-10-15 补登 #2」判据块（两级开关 GOT_REGIME_JUMP_SHADOW/PENALTY + REGIME_JUMP_LAMBDA=0.25、λ 标定表 σ=0.4929 六档、影子 5 交易日四判据 clock_start=2026-10-16、回滚键）。代码落地：`MarketRegime.raw_regime_score`（schemas.py，不参与决策）；`aggregator.py` `_jump_argmin`/`_apply_regime_jump_model`/`_compute_regime_jump_shadow` + call site 四分支；`persistence.py` `load_regime_jump_history`；`archive.py` `SHADOW_REGIME_JUMP_ARTIFACT` 渲染 + 进度行 + `archive_daily_run` ② 搬运分支（防原子替换删当日影子产物）；`scripts/calibrate_regime_jump_penalty.py` 标定脚本；`.env.example` 同步；`tests/test_node6_regime_state.py::TestRegimeJumpModel` 7 例（conda + .venv 双 31 passed）。
*修订（2026-10-15，第二批拍板轮：P1-1 阈值 + 情绪三出口 + OPEN-D10/D3 联动等 9 项，零代码改动）*——逐项：**A1** P1-1「其他」板块门维持 50（glue 语义下 45/50 连续无失灵差异；当日分位否决；50→45 仅失灵实证时再议，落 :420 注记）；**A2** OPEN-2 情绪三出口：删 `trading_signal`（53 日零消费）+ 瘦 `contrarian_signal` 归并 `stage_state` + `sentiment_dispersion` 拆「无数据/真·高一致」两态留观（落 :249）；**A3** §9 #7 antibias 判据补「仅计有买入/持有标的交易日」+ 无标的日落 `{skipped_reason: no_actionable_target}`（落 :548）；**A4** #12 超范围 3 env 键（SCORING_V2/KEYWORD_WEIGHT/KEYWORD_EXACT_BYPASS）保留，全默认关零风险（落 :477）；**A5** #12 盲区候选选拍 A（FALLBACK 收缩到 PROMPT 12 个；`family_keywords.py:145`「刻意不告知」注释为反证，实施前须与负责人确认该语义是否被本拍板覆盖）（落 :477）；**A6** 批准开 Phase 6-1 影子期（F3 五档/F4 分钟K 已实证；F5 竞价段待交易日补测；影子开关与判据随实施稿出）（落 :455）；**A7** `REGIME_JUMP_LAMBDA` 维持 0.25 缺省（0.5σ 纪律缺省；λ≥1.0 钉死锚点态作废；影子读数 clock_start=10-16 触发再复核）（落 :479）；**A8** OPEN-D10 direction 语义污染选 ① 修源头（映射表改 positive/negative/binary，漂移类型由 `category_tag` 承载），属新 WI 归下轮，修后回填重算 P6 报表（落 :290）；**A9** OPEN-D3 confidence gate 取值/改结构延后至 A8 落地+报表重算后联动裁（现曲线被污染：162 误判样本 conf=0.8 整档 149，倒挂主因）（落 :290）。实施排期：A2/A3/A8 属下轮 WI；A5 实施前须澄清 :145 注释；A6 随实施稿；其余零动作。
*修订（2026-10-15，实施轮：A2/A3/A5/A8 当日落码，A6 实施稿出，A4 核对结项）*——**A2** OPEN-2 三出口落码：schemas 删 `trading_signal`/`signal_confidence` + 新增 `sentiment_dispersion_state`（no_data/normal/high_consensus）+ `contrarian_signal` 归并 `stage_state.contrarian_alert` 单源 + `_classify_reflexivity` 收窄只回 stage（置信度三常量退役）；11 测试文件 kwarg 清理，old-json 兼容测试保留；回归 21+35+174 passed。**A3** antibias 两半落码：无 actionable 分支落 `skipped_reason: no_actionable_target` 观测行 + 判据补「仅计有买入/持有标的交易日」；回归 6 passed。**A5** family FALLBACK 收缩至 PROMPT 12 族；回归 26+12 passed。**A8** OPEN-D10 源头修复实为 5a4f29f（10-11）已落地，本轮补：库内 771 行 direction 全净核验（P6 upsert 自动重写）+ 报表重算 [`reports/param_calibration_20261015.md`](../../reports/param_calibration_20261015.md)（方向准确率 39.4%，与 10-06 取证 44% 差异归因样本窗口）+ calibrate 脚本 per-source 0.0% 展示缺陷修复（新增 `_per_source_direction_accuracy()` 独立重算）。**A9** 前置已满足但负责人未给新裁决，「降门槛至 0.60」仍维持 T4 禁用不改。**A4** 三 env 键核对在册（.env.example:990-992）零动作结项。**A6** 实施稿 [`plans/Phase6-1_盘中闸门影子期实施稿_20261015.md`](plans/Phase6-1_%E7%9B%98%E4%B8%AD%E9%97%B8%E9%97%A8%E5%BD%B1%E5%AD%90%E6%9C%9F%E5%AE%9E%E6%96%BD%E7%A8%BF_20261015.md) 已出（三开关+三时点判据+I1-I6 口径+落码清单 10 项），**待负责人批准后落码，本轮不动 .env.example**。

*修订（2026-10-15，Phase 6-1 落码轮：A6 批准后实施稿 §4 十项全落码）*——**A6 已落码**：① `realtime_types.py` 五档量价四字段（bid/ask_prices/volumes，to_dict optional 上报）；② 数据面三源：mootdx `get_realtime_quote` 补 bid/ask_volumes + 新增 `get_minute_data`（TCP minute()）、akshare 腾讯 fields 9-28 五档解析、efinance 列名变体探测（缺列 None 走 I1 降级）、`base.py` stub + manager failover 路由；③ `schemas.py` `IntradayVerdict`/`IntradayShadowRecord`；④ `nodes/intraday_confirm.py` 三时点纯规则闸门（reject>confirm>wait 优先级、几何平均置信度、委比/高开幅/VWAP 判据、候选读 portfolio_decision.unified_scoring TopN、`intraday/{session}/verdicts.json` + 当日 `intraday/summary.json` 合并，零 LLM）；⑤ `catalyst_config.py` 三开关（ENABLED 缺省 false / SHADOW 缺省 true / TOPN=8，注释载 6-4 转正前一票否决线）；⑥ `main.py` `--got-intraday` + `--intraday-time {0926,1125,1445}`（非交易日跳过）；⑦ `archive.py` `archive_daily_run` intraday/ 搬运分支（防原子替换删当日盘中产物）+ `load_intraday_shadow_record`；⑧ `.env.example` 三开关块 + 四阈值键；⑩ `tests/test_intraday_confirm.py` 23 例全绿（含原子替换存活 + loader 往返），邻接回归 test_realtime_types/test_archive_run_counter 17 passed、fetcher 三件 18 passed。**影子期排期步骤（待负责人启动）**：schtasks 三时点注册 + F5 竞价段 9:15-9:25 补测；判据登记见 verification.md 2026-10-15 补登 #3。
*修订（2026-10-15，三问裁决 Phase D/D3/D4 落码轮 + F-1 测试污染事故处置）*——三项：**D3 门控骨架**：`GOT_LANE_BUDGET_ENABLED`（catalyst_config.py:387，缺省 0）→ `_allocate` 预算行前门控块（portfolio_decision.py:5205-5209），`=1` 时 `raise NotImplementedError`——接线被 D1 标定判据阻塞（verification.md「2026-10-15 晚间补登」节），O3 纪律禁止静默等权旁路。**D4 trace 增强**：`GOT_LANE_BUDGET_SHADOW=1` 时 `lane_budget_split_shadow` 道条目内新增 `lane_budget_applied`（恒 false 直至 D3 转正）/`would_be_split`（screener sector_type 词表→sector_role 词表映射 `_stype_to_role`，miss→unknown，假想预算比=LANE_BUDGET_PARAMS[lane]×n/Σ，纯计算零决策）/`catalyst_supply_by_lane`（P5 同门槛 0.7，供数 `_score_candidates`→`_last_catalyst_supply` normalize_sector_name 归一化键，查询侧同归一化）；冒烟实证 2 主线+1 埋伏 → would_be_split={mainline:0.7843, ambush:0.2157} 和=1、无幽灵条目、catalyst 查表命中。schemas.py `lane_budget_split_shadow` description 同步。**F-1 测试污染事故**：4 个测试 harness（test_bear_entry_gate/test_meg_momentum_exhaustion_gate/test_winrate_optimization/test_family_topping_suppression FtsGate）不 chdir + stub universe 残缺形态 + GOT_FAMILY_TOPPING_GATE_ENABLED=1 → F-1 快照分支把 stub 写进 repo cwd 生产归档（1013/1014/1015 三日实锤 mtime 晚于主 run 1-5 小时）；修复=实例级打桩 `node._save_candidate_pool_snapshot = lambda *a, **k: None`（FxgPhase2 harness/orchestrator.py:79 同款先例），全矩阵 6 文件 134 passed × 2 轮 mtime 冻结铁证；污染文件删除（md5 留痕 .review_tmp/*.bak）。**⚠️ D1 数据地基结论：candidate_pool 6 日快照全部无效（1012 旧 getattr bug 全空行 + 1013-1015 测试 stub 单行）→ D1 回测样本源归零**，D1 报告（n=2）作废，样本自修复后重新积累、按 C4 判据重跑。

*修订（2026-10-20，用户裁决跳过影子纪律：D3 分道预算 + ACTIVE 转正 + D4 union + 决策编排层留痕，直接生效）*——四项：**① D4 合并改 union**（`stock_screener.py` `_filter_got_finalists` 新增 `lane_merge_mode` 参数，缺省 `topn_fill` 保 `--screener` 展示入口逐字节不变；Phase 2 生产路径传 `"union"` → 主线仍 Round 5 top_n 截断、埋伏道 `lane_finalists` 全量追加不丢，`lane_overflow_n` 恒 0，撞票仍归主线；`_merge_lane_finalists` 抽方法供单测；生产 `unified_scoring` 上限 10→13）。**② D3 分道预算真接线**：`_allocate` 删骨架 raise，`GOT_LANE_BUDGET_ENABLED`（缺省翻 1、call-time 直读）时 `per_stock_budget = buy_budget × w(lane)/Σw(lane(top3))`，恒等式 Σ = buy_budget（消除「等分×角色打折」的混合道预算蒸发 0.85B / 纯埋伏 0.55B）；选股仍取复合分 top3（不引入跨道单尺重排）；`_stype_to_role` 提升模块级与 C4 trace 共用（裸 `mainline`＝schema 缺省＝身份缺失 → unknown，不设别名）；D3 生效时 `sector_limit_detail` 补 `lane/lane_weight/lane_budget_applied` 供复算（门控在开关内）；`=0` 时 allocation JSON 与 C4 trace 道归属逐字节回旧路径。**③ ACTIVE 转正**：`GOT_AMBUSH_SPLIT_ACTIVE` 缺省 `0→1`（catalyst_config 登记 + portfolio_decision 运行时消费点两处同步），拦点#1 action lift 与拦点#8 tech 折算生效，埋伏道过闸票 priority≥55 可达 `buy_dip` 进 `buy_candidates`——这是 D3 有货可路由的前提；bear 闸豁免 2026-10-13 已无条件，不随本开关。**④ 决策编排层留痕**：`PortfolioDecision.trade_plan_log`（list[str]）+ `decision_plan.reconcile_log_lines/assemble_log_lines` 纯函数 + `run()` 两处接线回填 + `archive._append_phase2_reasoning` Node 7 段「### 决策编排层（trade_plans 装配/对账）」子块（空列表不渲染，off 态逐字节不变）。**判据降级**：原 C4 四判据（D1 分箱显著区分度 + Layer 2 积样 ≥20 交易日/≥30 票 + version bump + 基线 diff）改为事后验证——新交易日自然积累带 `sector_type` 标签的 candidate_pool 样本后重跑 `scripts/backtest_lane_budget.py`（该脚本 lane 判定已改优先读标签、无标签回退 sector.json 名单），区分度差即 env 回滚。`SCORING_FORMULA_VERSION` bump `2026-10-15.1`→`2026-10-20.1`（跨版本前向统计不可混池）。**纪律注记**：跳过「影子 ≥10 交易日」为用户明示裁决（2026-10-20），非纪律违规，出处见 verification.md「2026-10-20 转正补登」节。

*修订(2026-10-21,复核订正轮,零代码)—— ① §7 新增 #18:问财「军贸概念」成分跨查询漂移(同日两探针 30 只互斥、与生产 universe 15 只零交集;601778 TDX/东财 31 板块零军工),池级蹭概念漏网由新裁判终选兜底(insufficient_evidence 清标签 watch),三候选修法待裁决; ② §8 新增 #16:FXG 基线实例裁判产物缺判据落盘(4 票仅 601778 有 sector_verify_unverified 留痕,3 票无判据可复算,§8 #10/#13 同谱系),处置挂起待查; ③ verification.md「FXG 族差归因口径」行复核订正:候选池 37 行 family/sector_type 与 fxg excluded_sectors 磁盘证据齐全,集合差归因实际可做,当日 EXCLUDE 仅触发「其他」族、军工族完整在池。commit 670ba70/edba033。*
*修订(2026-10-21,板块校验误伤修复实施轮)—— §7 #18/#19 由「待裁决」转「已实施」（用户裁决：#18 选②行业过滤词、#19 选①实际板块名透传、检索源白名单扩容 3 域）:① `stock_screener.py` `concept_industry_map` 补「军贸概念」行,既有行业过滤由 no-op 转生效,绿电/消费漂移票入池前被剔;② 新增 `sector_query_board` 字段链路（成分股 dict→universe→`ScreenerStock`→Node 7 检索词与 `boards` 首位）,Node 6 标签仍作 intel_map 键/FXG/family/归档口径,空串逐字节回旧行为,`candidate_pool.json` universe 行补该键;③ `EVIDENCE_SOURCE_ALLOWLIST` 12→15 域（sohu/qianzhan/southmoney）,单源约束与身份护栏不变（10-20 探针已证当日 off-list 22 条中 21 条过不了护栏,故不承诺召回提升）。回归 `test_verify_candidate_sectors` 16 + `test_sector_evidence` 12 + 新增 `test_junmao_industry_filter` 2 + `test_family_topping_suppression`/`test_ambush_lane_split` 89 全绿;端到端 001400 实名检索 `sector_available=True`;判据见 verification.md 2026-10-21「板块校验误伤修复」节。*

*修订（2026-10-24，ECS 迁移实跑发现，零代码改动）* —— **新增 §7 待查：Node 4 影子产物日期口径不一致**。`src/got/nodes/news_analysis.py:1088` 用 `date.today()` 拼 `data/got_daily/<today>` 再写 `shadow_low_events.json`，而整条链路的 `run_date` 由 `archive_daily_run(run_date=...)`/`orchestrator.run(check_date=...)` 传入——两者在追补历史日期时不等。实测后果：`GOTOrchestrator(use_mock=False).run(check_date=date(2026,10,23))` 在周六 2026-10-24 复跑，除正常写 `20261023/`（23 个产物）外，额外生成 `20261024/shadow_low_events.json`；而 `archive.py:1467` 的目录枚举只按 `%Y%m%d` 解析、不做内容校验，该空壳日会被 `_count_valid_shadow_days`/跨日读取当成一个交割日计入影子进度。处置：追补后手动删除该空目录（已在 `deploy/README.md` 记录）；根治方向是把 `day_dir` 也改成 `run_date`，涉及 Node 4 内 6 处 `date.today()`（:571/:1088/:1094/:1119/:1159/:1223/:1287），需单轮实施+影子回归，暂不随迁移顺带改。

*修订（2026-10-27，新闻快照采集落地时实测发现，零代码改动）* —— **新增 §7 待查 #22：CLS 电报分页不前进，`limit` 深度是假的**。`fetch_cls_telegraph(limit)` 以 `last_time = roll[-1]["ctime"]` 翻页（`src/got/news_feeds.py:309`），实测该 endpoint 忽略 `last_time`：13:40 盘中分别请求 `limit=20 / 60 / 200` → 返回行数 20 / 60 / 200，但**唯一标题仅 20 / 20 / 21 条**，时间跨度同为约 13:00:41→13:35~13:40（35–40 分钟）。即 Node 4 `limit=120`（6 页）中后 5 页是同一批最新电报的重复，白耗 5 个签名请求；窗口深度无法靠加大 `limit` 延长，CLS 真实可得窗口恒为「最新约 20 条」，docstring「覆盖约 1–3 小时」与实测不符。影响：① 快照每小时一批时 CLS 峰值仍漏约 20 分钟/小时（东财 30 条≈80 min、见闻 2.5h、新浪 4.2h 均被 1h 覆盖）；② CLS 抓取约 5/6 的请求浪费在重复页。处置：**挂起待查**（先确认是否存在正确的分页游标参数或其它 CLS 入口，再决定「limit 降到 20 省请求」还是「换入口补深度」）。判据：改后同一时刻 `limit=20` 与 `limit=120` 的唯一标题数应显著不同，且 CLS 窗口跨度 >2h。
