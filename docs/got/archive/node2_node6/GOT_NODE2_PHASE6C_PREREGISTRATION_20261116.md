# GOT Node 2 Phase 6c 预注册：阈值 population 召回（2026-11-16）

> 本文件在 Phase 6c 召回探针运行前写定，冻结主指标、窗口、容量口径、事件排除代理与
> 判定规则。运行后只回填读数，不改定义；任何事后新增阈值/臂必须标 `post-hoc`，
> 不进验收闸门。

## 1. 目标与优先级

用户裁决（2026-11-16）：**高收益板块必须在 K=30 短名单里**，否则下游无法补救。
主指标 = **阈值 population 召回**，不是 IC、不是 top-k 精度；验收线 **80%**。
最终 KPI 仍是选中集前向超额（block CI + FDR + OOS），但召回未达标前不进入超额优化。

Phase 5 已证明：57 日窗的强度因子/top3 超额结论在扩史 OOS 不复现，排名层无正 alpha。
Phase 6c 不再问「排序 IC 是否显著」，改问「短名单装没装下高收益板块」。

## 2. 数据与窗口

| 项 | 冻结口径 |
|---|---|
| 数据 | `data/_replay/board_ohlcv_cache.json`（358 板 / 581 交易日 / 2024-06-18 起） |
| train | `2026-08-01 ~ 2026-11-14` ∩ 归档日 ∩ 缓存日（Phase 5 同口径，约 58 日） |
| OOS | `2024-06-18 ~ 2026-07-31`（缓存全交易日，约 516 日；时间上更早，按预注册视作 OOS） |
| combined | train ∪ OOS，仅背景读数，不作验收 |
| 收益 | T+1 开盘 → T+h 收盘；缺任一端剔除，不插值不填充 |
| 基准 | 同日全缓存有效板块等权收益（Phase 5 同口径） |

## 3. 当日宇宙与短名单

1. **可入选宇宙** `U_t`：当日缓存有日期 t、板内索引 `j ≥ MIN_BARS-1`（20，需 20 日因子）、
   `raw_metrics_at` 有效的板块。短史板块在当天不可入选，也不进 population（不可归因于筛选）。
2. **短名单** `S_t`：直接调用生产函数 `AggregatorNode._pre_rank_features(features)`
   （K=`PRE_RANK_K`=30），不传 `universe`，不接 A6 glue、lifecycle/time_weight、lane 门
   ——缓存无这些状态（与 Phase 5 同限制）。
3. `lane_hint` 不参与短名单池过滤；本探针不重建车道。

## 4. 主指标（冻结）

### 4.1 阈值 population

对 h=5、绝对阈值 θ=8%：

`P_t = {c ∈ U_t : r_c(t,h) ≥ θ}`

**容量充足日**：`1 ≤ |P_t| ≤ K`（K=30）。
**溢出日**：`|P_t| > K`，单独登记，不混入主指标（容量不足以 80% 数学上不可行）。
**空 population 日**：`|P_t|=0`，无召回定义，剔除并在 coverage 登记。

**日召回**：`recall_t = |P_t ∩ S_t| / |P_t|`。

**主读数**：容量充足日的 **日加权召回** = `mean_t recall_t`（每日等权，不按 population
大小加权）；同时报中位数、p10/p90、block CI95、日数。

### 4.2 事件排除（主口径）

「安静赢家」= `P_t` 中**窗口内无单日暴涨**的板块：T+1..T+h 任一日
`close[k]/close[k-1]-1 ≥ 4%` 即判为事件板并排除。这是 node4 催化后验归因可用前的
**interim 代理**（计划已冻结），不是最终口径；终态由 node4 事件归因替换。

- **主验收**：安静赢家、容量充足日、T+5、θ=8% 的日加权召回 ≥ **80%**。
- **诊断**：未排除事件的 raw 召回同时报出；两者差异即「事件板是否更易入名单」。
- 若某日安静 population=0，该日剔除；coverage 记录剔除日数。

### 4.3 次级阈值（同一家族，描述性）

| 名称 | 定义 |
|---|---|
| `abs10` | 绝对 θ=10% |
| `excess5` | 超额 ≥5%（个股收益 − 当日全缓存等权基准） |
| `quiet8` | θ=8% 且排除窗口内单日 ≥4% 暴涨（主口径） |

T+5 为主；T+10/T+20 仅描述（population 大 2–3 倍，80% 多数阈值下数学不可行，不设验收）。

## 5. 次级读数

1. **top5 赢家召回**：当日 `U_t` 按 T+5 收益降序取前 5 为赢家，
   `|S_t ∩ top5| / 5`；日加权；随机基线 = `K/|U_t|`（期望捕获比例）。
2. **安静赢家埋伏侧门代理**：对 quiet8 population，用当前生产 4 维结构吸筹分
   `SectorAnalysisNode._compute_ambush_score(df, indicators)` ≥ `ACCUMULATION_WATCH_FLOOR`
   （0.30）的比例。**这是结构分代理，不是完整 6 维 `_compute_ambush_score_v2` +
   蓄水池升格路径**；后者缺跨日 phase/RRG 轨迹，列为后续探针，不得用本代理宣称侧门通过率。
3. **随机基线**：同一日 `K/|U_t|`，与主召回逐日配对，报差值 block CI。

## 6. 统计

- 日簇 moving-block bootstrap：块长 = h，2000 次，seed=42；报 `mean` / `ci95` /
  `n_days` / `n_blocks` / `effective_days`。同时报中位数与 p10/p90（不依赖 bootstrap）。
- 主指标是比例，不做「显著 >0」闸门；80% 是绝对验收线。
- 阈值家族 `{abs8, abs10, excess5}` 的 FDR 只在未来「新路径 vs baseline」配对检验时启用：
  p = 日配对 `recall_new − recall_base` 的 block bootstrap 单侧 p，BH 家族 3 项，q<0.10；
  本轮 baseline 不触发 FDR 闸门。
- 溢出日、空 population 日、短史不可入选日均单独计数，不静默丢弃。

## 7. 判定规则

1. 主口径（quiet8、T+5、容量充足日）**<80%** → 现行短名单不合格；Phase 6c 进入
   筛选路径重构（node6 多源融合/召回导向截断），不得先调 K 或改因子权重。
2. **≥80%** → 仍需 node4 事件归因替换 interim 代理后复验；复验通过才可关闭召回缺口。
3. 任何新路径验收：主召回 ≥80% **且** 选中集前向超额 OOS block CI95 下界 >0
   **且** 同一预注册家族 BH q<0.10；未过不进 shadow、不切生产。
4. 不因本轮结果改 `PRE_RANK_K`、不改 `STRENGTH_WEIGHTS`、不恢复硬桶。

## 8. 边界

- OOS 是向更早时间外推，不是未来样本；2024–2025 市场结构与 2026 不同。
- 存活偏差：358 板为当前清单，已退市/合并板块不在内；相对比较仍有效，绝对水平有偏。
- 因子/短名单为缓存重算口径：无 A6 glue、无 lifecycle/time_weight、无 lane 门、
  无资金/事件数据；生产短名单可能不同。
- 事件排除是单日 ≥4% 代理，非 node4 催化归因； quiet8 是主口径但仍是 interim。
- 本探针只读，不写生产状态、不改参数、不新增影子开关。

## 9. 产物与复现

- 脚本：`scripts/audit_node2_recall_probe.py`
- 读数：`data/_replay/phase6c_recall_probe.json`（`.gitignore` 的 `/data/` 下，不入库）
- 预注册：本文件；运行后只回填报告，不改本文件定义。
