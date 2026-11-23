# Node 6 闸门消融报告（2026-11-18）

> 口径冻结：[`GOT_NODE6_GATE_ABLATION_PREREGISTRATION_20261118.md`](GOT_NODE6_GATE_ABLATION_PREREGISTRATION_20261118.md)
> （冻结哈希 `dde689130dce…`；文件在运行后追加过更正追记，当前文件哈希见 JSON
> `protocol_sha256_current`）。读数：`data/_replay/node6_gate_ablation.json`。
> 执行：`python scripts/audit_node6_gate_ablation.py`（只读离线，约 15s）。

## 0.0 时代边界（2026-11-18 复核，必须先读）

51 个可分析日里，**只有 20261116 一日是 v2 lane 架构**（`confirmed_sectors`
行带 `lane_hint`）；其余 **50 日是 v1 桶时代**（无 `lane_hint`，node6 候选来自旧
`active_mainline`/`ambush` 等桶，20260814–20261110）。因此：

- 本报告所有闸门读数 = **v1 桶时代的历史读数**，**不得迁移到当前 v2 代码**；
- v2 lane 架构：归档 n=1 日、候选 1 个，**不可判** → 判定为「归档不足」，
  待累计 **≥10 个 v2 交易日**后用同一脚本 `--json` 重跑（`schema_era_days` 已落 JSON，
  `by_era.v1/v2` 分层输出）；
- 预注册 §1 的「52 个 v2 语义日」只指 `classification` 词表
  （actionable/caution/exclude），**不等于 node2.v2 架构**，已加追记。

## 0. 结论（v1 桶时代，50/51 日）

**没有闸门达到「价值破坏」的退役线**；唯一显著的是**主线 TOP-N/评分截断为保护性**。
v2 lane 架构的闸门行为**尚未测量**。

| 闸门 | n 压制 | 配对日 | Δ（压制−保留） | CI95 | 判定 | 动作 |
|---|---:|---:|---:|---|---|---|
| 主线 TOP-N=12 + score≥50 截断 | 101 | 13 | −1.12pp | [−2.22, −0.14] | **protective** | 保留 |
| 主线过热准入 >0.3 | 36 | 16 | −0.49pp | [−2.18, +1.13] | null | 保留（两段符号翻转） |
| 主线低分 <50 | 16 | 8 | −1.93pp | [−4.14, +0.08] | insufficient_power | 保留 |
| 主线硬拒绝 | 9 | 7 | −0.74pp | [−6.06, +4.32] | insufficient_power | 保留 |
| 埋伏 G4 吸筹 | 94 | 16 | +0.19pp | [−1.33, +1.68] | null | 保留（两段符号翻转） |
| 埋伏 G3 拥挤黑名单 | 6 | 5 | +0.90pp | [−1.68, +3.48] | insufficient_power | 保留 |
| 埋伏 G2 防买顶 | 2 | 2 | −0.92pp | [−2.93, +1.09] | insufficient_power | 保留 |
| 埋伏 G1 利空否决 | 0 | 0 | — | — | **inert** | 保留（风控闸门，登记空转） |
| cooling 风险标注 | 78 | 30 | −0.23pp | [−1.79, +1.43] | null | 保留（hold/reduce 职能） |

- **T+10 稳健性**：截断仍 protective（−1.45pp [−2.79, −0.11]）；过热 −0.43pp
  [−4.02, +3.73]、G4 +1.57pp [−0.85, +4.11] 均跨 0；**不改变任何判定**。
- **保留集绝对超额**（主线路，T+5）：**−0.49pp [−1.09, +0.17]**（48 日）——
  Node 6 主线选出的板块整体没有跑赢板块等权基准；这是上游排序键/召回问题，
  **不能靠删闸门修复**（删闸门只会把同样为负的 caution 桶并进来）。
- **新发现（池准入层，不是单一闸门）**：`ambush/pool_admission`（未进正式池的埋伏候选：
  蓄水池 `no_catalyst`/`data_missing`、容量驱逐、排队/名字漂移）T+10 超额
  **+2.42pp [+0.87, +3.84]**、T+5 +1.06pp [−0.01, +2.08]。post-hoc 分解：蓄水池行
  **h5 +1.30pp [+0.09, +2.53]、h10 +2.98pp [+1.32, +4.59]**（122 行/21 日）是驱动项；
  「其他未准入」h5 +1.02pp [−0.18, +2.14]、h10 +1.37pp [−0.27, +3.04] 不显著。
  方向：**「无合格催化 → 蓄水池」的池准入在 T+10 排除了后续跑赢的板块**；该分解是
  post-hoc，不进预注册判定，**不据此改代码**，转 §6c 侧门专项独立预注册。

### 0.1 结构前提：K=30 只是补足，双线不是 Node 2 的候选切分

Node 2 交付的是 `features[]` + `candidate_universe[]` + 描述性 `lane_hint`；Node 6 的
候选来源有三支，其中两支**不受 K=30 约束**：

| 路径 | 取数 | 受 K=30 约束 |
|---|---|---|
| 主线 | `_build_groups_from_features(sector.features)`：全量 `lane_hint=mainline` → 按族分组（每族 ≤3 成员）+ `attack_power` 5 档裁剪 | **否** |
| 埋伏 | `_lane_details(sector, "ambush")`：全量 `lane_hint=ambush` → G1–G4 → B 公式 → 正式池/蓄水池 | **否** |
| 补足 | `_pre_rank_features(features, candidate_universe)` 按 `ma60_bias` 取 K=30，只补 cooling/exhausted/defensive/neutral/launch 行；总候选 `MAX_GLUE_CANDIDATES=40` 封顶 | 是 |

**注意**：本节描述的是 **2026-11-16 起的 v2 代码**；本报告审计的 50/51 日
（v1 桶时代）并不是这套扫描。代码：`aggregator.py::_collect_sector_candidates`（步骤 1/3/4）、
`_build_ambush_channel`（3723）、`_lane_details`（1248）、`_LANE_GROUPED=("mainline",)`（152）。
**所以「node2 K=30 直出」只对补足部分成立**；双线是 Node 6 在全量特征表上按 `lane_hint`
做的角色分派，不是 Node 2 分桶。若要让 Node 6 只判 K=30，需要改上述两处全量扫描——
这是契约级变更（重写候选集并作废本报告读数），**登记为待裁决项，本批不执行**。

## 1. 闸门原始证据与设计预期（清单补全；读数列为 v1 桶时代）

| # | 机制 | 原始证据条目 | 设计预期 | 本次读数 |
|---:|---|---|---|---|
| 1 | 主线 TOP-N=12 + score≥50 | `_classify_all_sectors` 注释（Bergemann/Black-Litterman：排名决定能不能进、角色决定仓位） | 截掉排名靠后板块，提高池质量 | **成立**（protective） |
| 2 | 过热准入 >0.3 | 2026-09-01 注释「压制过热、避免高位接票」 | 过热板块后续负超额 | 未成立（null） |
| 3 | 组拥挤（≥3 过热） | 2026-09-01「扩散成员死得比过热还快」 | 拥挤组整组跑输 | 并入 #2 桶，不可分 |
| 4 | 硬拒绝 | `_is_hard_exclude` 注释 | 极弱/末期背离板块跑输 | 方向一致但功效不足 |
| 5 | 成员继承 | 名额让渡（非截断） | 不影响池广度 | 不可分 |
| 6 | G1 利空否决 | 「★★★利空否决，否决权不可被 Agent 覆盖」风控 | 避免踩雷 | **零激活** |
| 7 | G2 防买顶 | Kargarzaseh et al. 2026「等确认再进=买在顶上」 | 热榜/已发酵板块跑输 | 功效不足 |
| 8 | G3 拥挤黑名单 | 「低关注度才是埋伏的利润来源」 | 被全网关注=来晚了 | 功效不足 |
| 9 | G4 吸筹确认 | 连续 3 日正流入 + 当日不净流出 | 吸筹板块后续上涨 | 未成立（null） |
| 10 | 蓄水池升格 | 跨日观察晋升 | 存量候选质量随时间改善 | 判据不重放，未判定 |
| 10b | 池准入（无催化/数据缺失） | 闸门通过但无合格催化 → 蓄水池；G4 数据缺失 → 蓄水池 | 等催化再进，避免裸奔 | **反向**（蓄水池 T+10 显著跑赢池；post-hoc） |
| 11 | 确定性催化提升 | 催化（conf≥0.6/impact≥2）×吸筹证据 | 催化板块加成 | 描述性 n=6，未定 |
| 12 | Phase 2 过热降权 | 三档乘性 ×0.75/×0.90 + 拥挤 ×0.90 | 过热板股票跑输 | 覆盖不足，未判定 |
| 13 | 分道预算 D3 | `GOT_LANE_BUDGET_ENABLED` 道权重预算 | 道内资金效率 | 样本未达 ≥20 日 |
| 14 | `attack_power` 5 档 | 弱市收缩主线组数 | 震荡市减少暴露 | 组结构未归档，未判定 |
| 15 | FTS 家族见顶 | 见顶家族持续压制（缺省关） | 见顶家族跑输 | 13 日产物，不动 |

**持仓风控职能分离（第 3 步）**：`cooling` 仍是独立角色（hold/reduce 标注，本次
CI 跨 0 但语义不被筛选路径绑架）；`exhausted` 在 v2 契约里映射为 `watch`（不进池），
持仓侧的 hold/reduce 由 Phase 2 thesis 四态状态机 + `holdings_intel` 承担
（2026-10-15 三问裁决），**不随闸门清理删除**。本批零改动。

## 2. 读数细节

数据面：51 个「v2 classification 词表」交易日（20260814–20261116；`20260817_pre_fix`
非交易日目录已排除）= **v1 桶时代 50 日 + v2 lane 架构 1 日**；1083 个候选行、
48 个可配对日（全部来自 v1 层）。归档名字→板块代码解析 **0 个未解析**
（G4/G3/G2/截断/过热全部命中 `board_ohlcv_cache`）。

### 2.1 主线截断（protective）

- 压制集 101 行/13 日，前向超额均值 −1.13pp；配对日 Δ = −1.12pp [−2.22, −0.14]。
- 分段：上半段 +0.13pp、下半段 −2.19pp → 保护性集中在近段；
  但 T+10 同向显著（−1.45pp [−2.79, −0.11]），不是单窗口噪声。
- 含义：TOP-N=12 + score≥50 把「更差的一批」挡在池外，**保留**。

### 2.2 过热准入（null）

- 压制集 36 行/16 日，Δ −0.49pp [−2.18, +1.13]；上半段 +0.87pp、下半段 −1.86pp。
- 36 行里没有 severity>0.5 的样本；「过热」实际只覆盖 0.3–0.5 档。
- 结论：**没有证据说它破坏价值，也没有证据说它保护价值**。按预注册规则保留，
  不用点估计退役。要裁决它需要更多过热样本（或把 severity 连续值当排序键另测，
  那是 Node 2 的问题，不是本闸门）。

### 2.3 埋伏 G4 吸筹（null）

- 压制 94 行/16 日，Δ +0.19pp [−1.33, +1.68]；上半段 −0.86pp、下半段 +1.24pp。
- G4 是全链路最活跃的闸门（69 日归档 174 次否决），但**对前向结果无可分辨贡献**。
  保留：一是 CI 跨 0，二是侧门存废应由「完整 6 维 v2 + 蓄水池」专项裁决
  （4 维代理不等于生产判据，见 `GOT_NODE2_PHASE6C_RECALL_REPORT` 的边界登记）。

### 2.4 G1 利空（inert）

- 69 日归档 `★★★利空否决` **0 次**。定位为风控闸门（防踩雷），不是筛选闸门：
  按预注册规则「风控闸门保留并登记空转」。代码、漏斗计数与测试保留。

### 2.5 风险标注（cooling）

- 78 行/30 日，Δ −0.23pp [−1.79, +1.43]：cooling 板块略跑输但不可分辨。
  `hold/reduce` 是持仓管理职能，**不随筛选路径退役**；本次零改动。

### 2.6 确定性提升（加成，描述性）

- 6 行/5 日，Δ −0.55pp [−1.73, +0.52]（T+5）、−1.30pp [−3.42, +0.94]（T+10）。
  样本不足，只登记；若后续 ≥10 行再看。

### 2.7 埋伏池准入分解（post-hoc，非预注册臂）

- 冻结桶 `ambush/pool_admission`：194 行/21 日，T+5 +1.06pp [−0.01,+2.08]、T+10 +2.42pp [+0.87,+3.84]。
- 该桶**不是「未经评估」**：`_build_ambush_channel` 对全量 `lane_hint=ambush` 行都跑 G1–G4；
  未进池的原因是 ① 无合格催化 → `reservoir(no_catalyst)`，② G4 数据缺失 →
  `reservoir(data_missing)`，③ 容量驱逐 / 当日新入上限 / 排队未入选
  （`RESERVOIR_MAX_SIZE` / `RESERVOIR_DAILY_NEW_ENTRY_MAX`），④ 名字漂移未匹配。
- post-hoc 分解（`descriptive_only`，不改判定）：`reservoir` 122 行/21 日
  **h5 +1.30pp [+0.09,+2.53]、h10 +2.98pp [+1.32,+4.59]**；`unadmitted_other` 72 行/18 日
  h5 +1.02pp [−0.18,+2.14]、h10 +1.37pp [−0.27,+3.04]。
- 归档完整度：早期 v2 日存在 pool/veto/reservoir 三件全空而仍有 ambush 行的日子
  （如 20260814），已按 `ambush_artifacts_ok=False` 从 ambush 侧配对中剔除；
  名字归一化（剥离 `\x00`／空白）后池/否决/蓄水池匹配的未解析名单为 0。
- 判定：**不改代码**。催化准入与侧门语义耦合（G2/G4/蓄水池/B 公式），单一读数不足以
  拆准入；quiet8 召回切片在该桶只有个位数赢家日、分母退化，**不作为证据**。

## 3. 本次代码清理

**已删除（死代码，零调用点）**：

- `src/got/nodes/aggregator.py`：`WAVE_LIFECYCLE_COEFF` + `_wave_coeff`
  （全仓仅定义与文档引用；`LifecycleState.time_weight` 已取代，2026-11-16 起
  `GOT_NODE2_TIME_WEIGHT_RANKING` 缺省 0 也不再乘）。
- `scripts/calibrate_wave_coeff.py`：唯一用途是给上述常量出建议值。
- 同步更正：`src/got/sector_lifecycle.py` 头注释、`src/got/node2/persistence.py`
  埋点 docstring、`docs/got/README.md`、`docs/got/plans/ambush_split_plan.md`
  S3/S5 状态、`docs/got/backlog.md` §1.G 追记、`docs/CHANGELOG.md`。

**未删除（证据不支持）**：本批全部筛选/风控闸门。预注册规则要求
`Δ CI95 下界 > 0` 才退役；本批 0 个达标。**不按点估计退役**。

## 4. 边界与下一步

1. 候选集 = 归档 `confirmed_sectors`（Node 6 实际候选），**不是全宇宙短名单**；
   v2 全量 features 归档仅 20261116 一日，无法重建 52 日的 point-in-time Node 2 全集。
   结构上见 §0.1：Node 6 的主线组（`_collect_sector_candidates` 步骤 1）与埋伏通道
   （`_build_ambush_channel:3723` / `_lane_details:1248`）都从全量 `features` 按
   `lane_hint` 取候选，K=30 只补 cooling/watch 行；因此「候选集」= lane 全量扫描结果，
   不是 Node 2 的 K=30 交付。
2. 52 日、48 个可配对日：过热/G4 的 CI 宽度约 ±1.7–3.5pp，只够否决
   「大到 2pp 以上的价值破坏」。要裁决 0.5pp 级效应，需要更多 v2 归档日。
3. 组拥挤（≥3 过热成员）与组成员继承无法从归档还原组结构，压制行并入
   `overheat`/`truncation` 桶；本报告不对单一子机制负责。
4. Phase 2 过热降权（`_compute_overheat_penalty`）与分道预算 D3 本次**未判定**：
   前者个股缓存+候选池标签覆盖不足（≤10 日）；后者沿用
   `scripts/backtest_lane_budget.py` 的 ≥20 日门槛，仍未达。
5. 埋伏池准入缺口（§0 新发现）建议单独立项：完整 6 维 v2 + 蓄水池的侧门探针
   （计划 §6c 待做第 1 项），本报告不据此改闸门。催化准入（`no_catalyst`）与四闸门
   耦合，需独立预注册才能拆解。
6. **时代边界（最关键）**：50/51 日为 v1 桶时代，v2 lane 架构仅 1 日 → 本报告不构成
   当前代码的闸门证据；「0 个闸门退役」在 v2 侧只表示「无证据」，不是「已证明无害」。
   待 ≥10 个 v2 交易日重跑后，再按同一判定规则裁决。
7. **K=30 键切换的外部效度**：归档 51 日的主线组/埋伏候选来自 lane 全量扫描，
   与 `ma60_bias` 无关，读数可直接迁移；受影响的是补足短名单里的 cooling/watch 行
   （按 2026-11-18 之前的老键排序）。主结论（截断 protective、过热/G4 null）不依赖
   这几行。要把补足部分也纳入，需 `ma60_bias` 上线后的新归档（当前仅 20261116 一日
   有全量 features）。

## 5. 复现

```bash
python scripts/audit_node6_gate_ablation.py \
    --json data/_replay/node6_gate_ablation.json
python scripts/audit_node6_gate_ablation.py --max-days 5 --horizons 5  # 冒烟
```
