# Node 6 闸门消融：清单 + 口径冻结（2026-11-18）

> 性质：Phase 3 执行件（闸门清单 + 预注册口径）。上游状态：6f 组合阶梯 `stop_6f1`、
> Node 2 短名单主键已转正 `ma60_bias`
> （[`GOT_NODE2_MA60_RANKING_PROMOTION_20261118.md`](GOT_NODE2_MA60_RANKING_PROMOTION_20261118.md)）。
> 本文只回答 **Node 6 闸门/车道机制对「筛选高收益板块」有无正贡献**；
> 不改 Node 2 契约、不调 `PRE_RANK_K`、不建补偿筛选层、不改因子符号。

## 0. 执行顺序与诚实声明

1. 先冻结本清单与口径（本文），再写脚本、再跑正式审计、最后按判定规则清理。
2. **诚实声明**：冻结前做过一次描述性粗读（同一归档、同一定义思路，未做 CI），
   仅用于确认数据面可测；粗读读数不进入判定，判定只看正式产物的 CI95。
   本文件在正式运行前落盘，产物 JSON 的 `protocol_sha256` 记录本文哈希。

## 1. 数据面（实测，2026-11-18）

| 项 | 读数 | 说明 |
|---|---|---|
| 归档日 | 72 个日期目录 / 69 个 `unified.json` | `data/got_daily/YYYYMMDD/` |
| v2 语义日 | **52**（20260814–20261116） | `confirmed_sectors[].classification ∈ {actionable,caution,exclude}` |
| 有 T+5 前向的 v2 日 | **49** | 需 `board_ohlcv_cache` 覆盖 T+1…T+5 |
| 候选行（板块×日） | **1119** | 上述 52 日 `confirmed_sectors` 全量 |
| 过热候选 | 36 行（severity>0.3） | 其中 `exclude` 10 行 |
| 埋伏否决日志 | G4 吸筹 174 / G3 拥挤 10 / G2 防买顶 4 / G1 利空 **0** | `ambush_veto_log` |
| 埋伏正式池 | 44 条（32 个不同板块） | `ambush_pool` |
| 确定性提升 | 6 行 | `reasoning` 含 `[确定性提升` |
| 板块前向缓存 | 358 板 × 581 日（2024-06-18–2026-11-09） | `data/_replay/board_ohlcv_cache.json` |
| 个股前向缓存 | 365 股 × 2026-06-01–2026-11-05（qfq close） | `data/_replay/stock_ohlcv_cache.json` |

〔2026-11-18 运行后追记：上表「v2 语义日 52」仅指 `classification` 词表
（actionable/caution/exclude），**不等于 node2.v2/lane 架构**。按 `confirmed_sectors`
行是否带 `lane_hint` 分层：**v1 桶时代 50 日、v2 lane 架构仅 20261116 一日（候选 1 个）**。
正式读数因此只作 v1 时代历史记录；v2 判定为「归档不足」，待 ≥10 个 v2 交易日重跑。
详见报告 §0.0。〕

**边界（不得越过）**：归档 `confirmed_sectors` 是 Node 6 当日**实际候选集**，
不是 Node 2 全量短名单（v1 归档只落桶成员；v2 全量 features 仅 20261116 一日）。
因此本审计回答「已进入 Node 6 的候选里，各闸门压制/保留的板块谁更好」，
**不回答**「全宇宙召回」；全宇宙召回归 Node 2 探针（32.23%/29.40% 已有登记）。
另：归档无 node3/4/5 的 point-in-time 重放件，glue 与资金流按当日归档原样使用，
属 `archive_approximation`（同 `replay_got_agent.py` 先例）。

## 2. 闸门清单（首批对象，逐项判定）

| # | 机制 | 代码位置 | 压制/作用对象 | 归档证据字段 | 可测性 |
|---:|---|---|---|---|---|
| 1 | 主线 TOP-N=12 + `score≥50` 截断 | `aggregator.py::_classify_all_sectors` | 排名靠后的 mainline/cooling 候选 | `classification=caution` + `composite_score` | 可测 |
| 2 | 过热准入 `OVERHEAT_ADMISSION_LIMIT=0.3` | 同上（含成员继承分支） | `overheat_severity>0.3` 的候选 | `overheat_severity` | 可测 |
| 3 | 主线组拥挤（同组 ≥3 过热成员整组拦） | 同上 | 拥挤组成员 | `frame_group` + `overheat_severity` | 仅可推断（组结构未归档，并入 #2 桶） |
| 4 | 硬拒绝 `_is_hard_exclude` | 同上 | `composite<40`，或 late_stage/mature_exhausted 且资金/消息背离 | `classification=exclude` + 字段 | 可测（n=10） |
| 5 | 组成员继承（不占名额） | 同上 | 非组锚点成员 | `classification` | 不可分（与名额耦合） |
| 6 | G1 ★★★利空否决 | `_check_negative_catalyst` | 埋伏候选 | `ambush_veto_log` | 可测（零激活） |
| 7 | G2 防买顶（注意力≥3 + 已发酵） | `_check_anti_top_buy` | 埋伏候选 | 同上 | 可测（n=4） |
| 8 | G3 拥挤度黑名单 | `_check_crowded_blacklist` | 埋伏候选 | 同上 | 可测（n=10） |
| 9 | G4 吸筹确认（含 `freeze_missing`） | `_check_accumulation_gate` | 埋伏候选 | 同上 | 可测（主，n=174） |
| 10 | 蓄水池升格 | `_check_reservoir_promotion` | 存量候选 | `ambush_reservoir` / pool | 半可测（判据不重放） |
| 11 | 确定性催化提升 | `_deterministic_catalyst_promotion` | 反向（加成） | `reasoning` 标记 | 描述性（n=6） |
| 12 | Phase 2 过热降权 | `portfolio_decision.py::_compute_overheat_penalty` | 候选股评分 | `unified_scoring` + severity | 依赖个股缓存覆盖率 |
| 13 | 分道预算 D3 | Phase 2 allocation | 预算分配 | `lane_budget_split_shadow` | 已有独立回测，样本未达 ≥20 日 |
| 14 | `attack_power` 5 档主线裁剪 | `_build_groups_from_features` | 主线组数量 | 组结构未归档 | 不可测（需新特征缓存） |
| 15 | FTS 家族见顶压制 | `_synthesize_family_suppression` | 家族 | `family_suppression` | 缺省关；13 日有产物，登记不动 |
| 16 | `WAVE_LIFECYCLE_COEFF` / `_wave_coeff` | `aggregator.py:145,189` | — | 无调用点 | **死代码（直接删）** |
| 17 | `time_weight` 排序/composite 折价 | `_apply_lifecycle_time_weight` | — | `GOT_NODE2_TIME_WEIGHT_RANKING` 缺省 0 | 已退役（零改动） |

不在本批：T1/T1-H 审查层（默认关，独立影子登记）、T3 仲裁（LLM 语义，非规则闸门）、
bear/attack_power 仓位闸门（改的是仓位不是板块筛选，留待持仓/风控专项）。

## 3. 指标与判定（冻结，禁事后改）

### 3.1 主指标

- 前向收益：`board_ohlcv_cache` **T+1 开盘 → T+5 收盘**；次口径 T+1→T+10。
- 超额：当日全部有前向的板块等权均值（基准）。
- 每组：**压制集 S**（被该闸门拦下的板块）vs **保留集 K**（同路径通过闸门的板块）。
- 日配对差：`Δ_t = mean(excess | S_t) − mean(excess | K_t)`；两集合任一为空则当日跳过。
- 聚合：`Δ` 的**日期簇 bootstrap CI95**（2000 次、seed=42，`date_cluster_bootstrap_ci`）。
- 次指标（召回）：`quiet8` 赢家 = T+5 绝对收益 ≥8% 且 T+1…T+5 无单日 close-to-close ≥4%；
  反事实召回增量 = `|S_t ∩ W_t| / |W_t|`（当日赢家分母），日等权。

### 3.2 判定规则（逐闸门独立）

| 条件 | 判定 | 动作 |
|---|---|---|
| `n_suppressed = 0` | `inert`（零激活） | 风控闸门保留并登记空转；筛选闸门进入退役评估 |
| Δ CI95 上界 < 0 | `protective` | 保留（压制集显著更差） |
| Δ CI95 下界 > 0 | `value_destroying` | **退役候选**（压制集显著更好） |
| 其余（CI 跨 0） | `null` | 保留，登记「无可分辨证据」；**禁止用点估计退役** |

判定用 T+5 主口径；T+10、赢家召回、分组（mainline/cooling）为稳健性切片，不改判定。
`n_suppressed < 5` 或覆盖日 < 10 的组只报描述性读数，**不进入退役**（功效不足）。

### 3.3 分组划分（互斥，覆盖全部候选）

非埋伏路径（`sector_role ∈ {mainline, cooling}`）：
- `kept` = `classification == "actionable"`
- `hard_exclude` = `classification == "exclude"`
- `overheat` = `caution` 且 `severity > 0.3`
- `truncation` = `caution` 且 `severity ≤ 0.3` 且 `composite_score ≥ 50`
- `low_score` = `caution` 且 `severity ≤ 0.3` 且 `composite_score < 50`

埋伏路径（`sector_role == "ambush"`）：
- `accepted` = `ambush_pool` 名单
- `G1/G2/G3/G4` = `ambush_veto_log` 按原因前缀归类
- `unevaluated` = 其余 ambush 候选（未进闸门流水线）
  〔2026-11-18 post-hoc 追记：此定义已证伪。实现桶为 `pool_admission`（role=ambush、
  classification=caution、未入正式池且不在当日否决日志；含蓄水池 `no_catalyst`/
  `data_missing`/`near_miss`、容量驱逐、当日新入上限排队、名字漂移），原因无法从归档
  区分，**不能断言「未进闸门流水线」**。该桶只作 `descriptive_only`，不进退役判定；
  读数与结构前提以 `GOT_NODE6_GATE_ABLATION_REPORT_20261118.md` §0.1/§2.7 为准。
  本追记不改冻结口径；正式运行所用文件版本 sha256=dde689130dce…。〕

风险标注：`role == "cooling"` 全量（hold/reduce 语义）单列，判定表：压制语义正确 =
CI95 上界 < 0（跑输 `actionable mainline`）。

## 4. 已知局限

1. 候选集 = 归档 Node 6 实际候选（见 §1 边界），不是全宇宙；不得据此改 Node 2 结论。
2. 52 个 v2 日中无 node3/4/5 的 point-in-time 重建，glue/资金流/热榜沿用当日归档。
3. 组拥挤闸门（#3）与成员继承（#5）无法从归档还原组结构，其压制行并入 `overheat`
   或 `truncation` 桶；结论只对「桶」负责，不对单一子机制负责。
4. Phase 2 过热降权（#12）若个股缓存覆盖率 <60%（候选股能算前向的比例），
   只登记 `unmeasured`，不写结论。
5. 分道预算 D3（#13）沿用 `scripts/backtest_lane_budget.py` 的独立预注册口径，
   本文不重判；`verification.md` 的 ≥20 日/≥30 票门槛未达前不动代码。
6. 闸门退役后下游（选股漏斗/Phase 2）的竞争关系会变；本审计的「压制集 vs 保留集」
   是一阶边际值，二阶段需在退役后跑 `--got` 观察与归档复核。

## 5. 产物

- 脚本：`scripts/audit_node6_gate_ablation.py`（只读离线，零生产写入）
- 读数：`data/_replay/node6_gate_ablation.json`
- 报告：`docs/got/plans/GOT_NODE6_GATE_ABLATION_REPORT_20261118.md`
- 登记：`docs/got/verification.md` + `docs/CHANGELOG.md`
