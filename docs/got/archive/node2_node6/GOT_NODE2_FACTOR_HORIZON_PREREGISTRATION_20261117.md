# GOT Node 2 factor × horizon 联合探针：预注册（2026-11-17）

> 性质：**只读离线探针**。本文件先于任何新臂运行冻结；运行后只回填读数，
> 不改因子定义、不改方向、不增删臂、不改 θ 缩放、不事后挑 horizon。
>
> 前置：Phase 6c/6d 的 52 个可测单因子与两个监督模型全部在 T+5 口径下 null；
> 计划 §6e 把 **N 本身视为搜索维度**，回答「因子有效性是否 horizon 条件化，
> (factor,N) 联合空间有无信号」。本轮只测 52 个已冻结因子在 5 个 horizon 上的
> 单因子、零拟合排序表现；不启动第②级混合、第③级模型或生产接线。

## 1. 数据与窗口

- 数据：`data/_replay/board_ohlcv_cache.json`（358 板 × 581 交易日，
  2024-06-18 ~ 2026-11-09；字段 `open/high/low/close/volume/amount/up_count/down_count`）。
- 每板按自己的日期索引取值；禁止全局索引切短史板块。
- `train` = 归档日 `2026-08-01~2026-11-14` ∩ 缓存日历；
  `oos` = 缓存日历 `2024-06-18~2026-07-31`；`all` = 两段并集。
  （沿用 Phase 5/6c/6d 的切分；OOS 是向更早时间外推，不是未来 holdout。）
- 因子只用 `<= t` 的数据；前向收益 = `T+1 open → T+N close`；两者不重叠，
  同一板块的因子值不读取 `t+1..t+N` 的 OHLCV。
- 缺失值不填补：窗口不足或任一输入为 NaN → 该板该日该因子缺失，不参与当日截面。

## 2. Horizon 与 θ（冻结）

N 网格：`{5, 10, 15, 20, 40}`；`N=5` 是与前几轮可比的基准臂。

θ 采用 √N 波动率缩放（对齐鞅探针；恒 sigma 移动）：

`θ_N = 0.08 × sqrt(N / 5)`

| N | θ_N |
|---:|---:|
| 5 | 8.00% |
| 10 | 11.31% |
| 15 | 13.86% |
| 20 | 16.00% |
| 40 | 22.63% |

数值实现取 `round(0.08*sqrt(N/5), 4)`，不按日/板块再缩放。
线性/复利/population-stable 缩放只作未来敏感性臂，本轮不跑、不作主判。

## 3. 标签（主/次）

- **主标签 `abs_N`**：`T+1 open → T+N close` 收益 `>= θ_N`；主闸门只用它。
- **次标签 `quiet_N`**：`abs_N` 且 `T+1..T+N` 无单日 close-to-close 收益 `>=4%`；
  短 N 诊断用，不参与主闸门/FDR。

容量口径：当日有有效前向收益的板中，`pop` = 主标签（或次标签）成员数；
仅 `1 ≤ pop ≤ K=30` 的日子计入召回，日等权。`pop=0` 与 `pop>30` 分别登记，
不混入召回；长 N 的溢出日必须诚实报告，不得删日或改 K。

## 4. 特征与排序（52 个，冻结）

主家族 = Phase 6c 的 41 个 `FACTOR_SPECS` + B 残余的 11 个 `RESIDUAL_SPECS`，
合计 **52** 个；键、方向、公式完全复用现有脚本，不新增/不重定义：

- `scripts/audit_node2_factor_ceiling.py:FACTOR_SPECS`（41；
  A 宽度动态 8 / B 已算层 11 / C 经典价量 12 / D 库函数 4 / E 截面结构 6）；
- `scripts/audit_node2_b_residual.py:RESIDUAL_SPECS`（11；
  launch 6 维、ambush 4 维、FAST 3 日涨幅）。

每个因子、每个 N、每日：

1. 当日有该因子值的板做截面 average-rank / N（并列取平均秩）；
2. 按预注册方向调整（`+1` 取高百分位，`-1` 取 1−百分位）；
3. 取调整后前 **K=30**（不足 30 全取；并列按 code 升序）；
4. `recall_t = |P_t ∩ top30_t| / |P_t|`（仅容量日；`P_t` 为主/次标签 population）；
5. 选中集超额 = 因子 top5 等权前向收益 − 同日全宇宙有效板等权前向收益。

**基线**：同一日、同一 N、同一标签，生产 `AggregatorNode._pre_rank_features(features)`
（K=30，现行 `PRE_RANK_FACTORS`）的召回/超额。主比较是逐日配对差：
`delta_t = recall_factor_t - recall_baseline_t`。

不新增以下附带族：隔夜/日内收益分解、完整跨板 lead-lag。二者需要各自的构造与
稀疏模型定义，本轮不把它们塞进 260 假设家族；如启动，另立预注册、另计多重检验。

## 5. 统计、闸门与多重检验

- 日读数先按日聚合；`block_bootstrap_stats`（2000 次，固定 seed=42）给 CI95 与
  单侧 `p_gt0`；**块长 = N**（持有期自相关），不随 horizon 混用。
- `train`/`all` 只作描述；主闸门只在 `oos` 上判定。
- **联合家族**：`52 因子 × 5 horizons = 260` 个 `(factor,N)` 假设；BH-FDR 对这 260 个
  OOS 召回配对差 p 值一次校正，`q < 0.10` 且：
  - OOS 配对差 `ci95` 下界 **> 0**；且
  - OOS 选中集 top5 超额 `ci95` 下界 **> 0**。
- 三个条件同时满足才 `pass=true`；不得用训练窗、IC 或事后方向挽救。
- `quiet_N` 次要读数只报召回/配对差，不参与 BH/FDR、不触发闸门。

## 6. 停止规则

- 任一 `(factor,N)` 过闸 → 该 horizon 的排序键候选，后续再走独立可行性/生产预注册；
  本轮不直接改生产 `STRENGTH_WEIGHTS`、不调 `PRE_RANK_K`、不进 shadow。
- 260 个全 null → 结论限定为「52 个已测因子在 N∈{5,10,15,20,40} 上无可用的
  单因子截面排序键」；不泛化为「任何组合/任何信息无效」，不跨 node3/node4。
- 长 N 溢出严重时，80% 召回多数日数学不可行的登记必须保留；长 N 主 KPI 看选中集超额，
  短 N 才把召回作为主读数，不把两者混为一个通过条件。
- 相位/年龄、完整 6 维 v2+蓄水池、成分股细粒度仍不在本探针内；未测不伪造 null。

## 7. 产物与复现

- 脚本：`scripts/audit_node2_factor_horizon.py`
- 读数：`data/_replay/node2_factor_horizon.json`（`/data/` 忽略）
- 报告：`docs/got/plans/GOT_NODE2_FACTOR_HORIZON_REPORT_20261117.md`
- 单测：`tests/test_node2_factor_horizon.py`（θ 缩放/联合家族 260/容量日掩码/
  块长=N/无前视）
- 复现：
  ```bash
  python scripts/audit_node2_factor_horizon.py \
      --json data/_replay/node2_factor_horizon.json
  ```
  冒烟：`--max-days 5`（只验管线，不作读数）。
- 运行前代码锚点：`d3e8cf8`；运行后报告记录 `generated_at` 与结果摘要。
