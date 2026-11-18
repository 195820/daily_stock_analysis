# GOT Node 2 组合阶梯 6f.1：五经济块等权预注册（2026-11-17）

> 性质：**只读离线探针，零拟合权重**。本文件先于 6f.1 任何 OOS 读数运行冻结；
> 运行后只回填读数与判定，不改块定义、因子归属、K、θ、窗口、BH 家族或闸门。
>
> 前置：Stage 0 并集上界已执行（报告
> `docs/got/plans/GOT_NODE2_COMBINATION_UNION_REPORT_20261117.md`）：五个 N 的
> OOS 并集召回 92.7%–95.2%，但并集中位 293–294、占宇宙 82.5%–82.9%，只是
> 近全宇宙的可行性上界。6f.1 才检验「30 槽位 + 五块等权」是否真的产生召回增量。

## 1. 数据与窗口

- 数据：`data/_replay/board_ohlcv_cache.json`（358 板 × 581 交易日，
  2024-06-18 ~ 2026-11-09）。
- `train` = 归档日 `2026-08-01~2026-11-14` ∩ 缓存日历；
  `oos` = 缓存日历 `2024-06-18~2026-07-31`；`all` = 两段并集。
- 因子只用 `<= t` 的数据；前向收益 `T+1 open → T+N close`；缺失不填补。
- 与 6e 完全复用 `_prepare_arrays` / `_day_context` / `compute_board_factors` /
  `compute_board_residual` / θ_N / 容量掩码，不重新推导因子或标签。

## 2. 五块与因子归属（冻结）

### 2.1 精确重复处理

Stage 0 已证 `b_rrg_ratio_20`（mom20）与 `e_market_rs_20`（mom20 − 全市场均值）
的 top30 每日完全相同（Jaccard=1.0，rank corr=1.0）。为避免块内/跨块双计同一暴露：

- **保留** `e_market_rs_20`（相对强度口径）；
- **5 块臂排除** `b_rrg_ratio_20`；
- **52 因子全等权控制臂仍包含全部 52 个**，以保持与 6e 的可比性。

这是公式等价的预注册去重，不是按 OOS 表现删因子。块臂共 **51** 个唯一因子。

### 2.2 块定义（每个因子只进一块）

| 块 | 因子（数量） |
|---|---|
| `trend_momentum` | `b_rrg_momentum_5`, `b_ma20_slope`, `b_high20_dist`, `b_ma_order`, `c_ma5_bias`, `c_ma10_bias`, `c_ma20_bias`, `c_ma60_bias`, `c_mom10`, `c_mom60`, `c_accel_5_20`, `c_reversal_5`, `c_new_high_count_20`, `d_adx14`, `d_macd_score`, `b_fast_3d_change`（16） |
| `relative_residual` | `e_family_rs_20`, `e_family_resid_mom_5`, `e_family_lead_5`, `e_market_rs_20`（4） |
| `breadth` | `breadth_ad_slope_20`, `breadth_ratio_mom_5`, `breadth_ratio_mom_10`, `breadth_thrust_10`, `breadth_persistence_20`, `breadth_price_divergence_20`, `breadth_price_divergence_5`, `breadth_balance_20`, `e_family_breadth`, `e_family_breadth_mom_5`（10） |
| `vol_volume` | `b_turnover_expansion`, `b_vol20`, `b_vcv20`, `b_ad_confirm`, `b_ad_slope_20`, `b_bb_width_pct`, `c_atr14_pct`, `c_obv_slope_20`, `c_pv_corr_20`, `d_bollinger_score`, `d_volume_price_score`（11） |
| `launch_ambush` | `b_launch_composite_score`, `b_launch_price_position_20`, `b_launch_breadth_level`, `b_launch_volume_ratio`, `b_launch_volume_expansion_5`, `b_launch_trigger`, `b_ambush_composite_4d`, `b_ambush_low_position_60`, `b_ambush_accumulation_score`, `b_ambush_probe_score`（10） |

合计 16+4+10+11+10 = **51**；加上被去重的 `b_rrg_ratio_20` = 52。

### 2.3 块分数与短名单

- 每个因子使用 6e 的方向调整后截面百分位（0–1，越高越好）。
- 每个块、每日、每板：块分数 = 该块内**有值因子**的等权平均；缺失因子不填补、
  不参与分母；块内全缺失则该板该块分数缺失。
- 每个块独立排序：块分数降序、并列按 code 升序，取 top30；top5 用于超额读数。
- 不做块间权重拟合；5 个块各成一条独立臂。

## 3. 臂与主指标

### 3.1 臂

- **主家族（25 臂，进 BH）**：5 块 × N∈{5,10,15,20,40}。
- **控制臂（不进 BH，仅描述）**：
  - `baseline`：生产 `AggregatorNode._pre_rank_features`（K=30）；
  - `four_factor`：四维 `strength_score`（`STRENGTH_WEIGHTS` 的四因子复合）；
  - `all_52_equal`：52 个因子方向调整百分位的等权平均（含 `b_rrg_ratio_20`）。
- 所有臂的 top30 / top5 使用同一日同一宇宙，确保可比。

### 3.2 标签与主 KPI

- N 网格、θ_N、abs_N 标签、容量口径（1≤pop≤30）完全沿用 6e：
  `θ_N = round(0.08×sqrt(N/5),4)`；`pop=0` 与 `pop>30` 登记但不进召回。
- 主 KPI：容量日 `recall@30 = |P_t∩top30|/|P_t|`，日等权，OOS 为主。
- 配对差：`delta_t = recall_arm_t − recall_baseline_t`；block bootstrap
  `block_len=N`，2000 次，seed=42。
- 次 KPI：top5 选中集等权前向收益 − 同日全宇宙等权基准；block CI95。

### 3.3 多重检验与闸门

- BH 家族 = **25 个块臂 × N**，对 OOS 配对差单侧 `p_gt0` 一次校正；
  q<0.10。控制臂不进 BH。
- 一个块臂通过需同时满足：
  1. OOS 配对差 block CI95 **下界 >0**；
  2. BH **q<0.10**；
  3. OOS top5 超额 block CI95 **上界 >=0**（不显著为负）。
- 任一块臂通过 → `proceed_to_6f2`（只表示可进入约束权重阶段，不是转正）；
  无块臂通过 → `stop_6f1`，不启动 6f.2，结论限定为
  「52 因子五经济块等权在 N∈{5,10,15,20,40} 无可提取召回增益」。
- 不调 K、不改块、不改符号、不因名义 p 值改闸门、不把控制臂塞进 BH。

## 4. 辅助读数

- 每个块臂的 OOS/all/train 召回、配对差 CI、q、top5 超额 CI；
- 每个块的因子数、覆盖率、每日块分数非空板数；
- 控制臂同口径读数；
- 容量日、零 pop、溢出、扫描日；长 N 溢出不得删日或改 K；
- 输出块定义与去重记录，供 6f.2 使用。

## 5. 停止与边界

- 6f.1 只测五块等权，不测 ridge/logistic/HGB、不测 lead-lag、不测相位/年龄；
- 不写生产、不进 shadow、不改 `PRE_RANK_FACTORS` / `STRENGTH_WEIGHTS`；
- 6f.1 通过也不等于 80% 召回可达；最终 KPI 仍是选中集前向超额；
- 若五块全 null，不泛化为「所有组合/所有信息 null」；6f.4 新信息另立预注册。

## 6. 产物与复现

- 脚本：`scripts/audit_node2_combination_ladder.py --stage block-equal`
- 读数：`data/_replay/node2_combination_block_equal.json`（`/data/` 忽略）
- 报告：`docs/got/plans/GOT_NODE2_COMBINATION_BLOCK_EQUAL_REPORT_20261117.md`
- 单测：`tests/test_node2_combination_block_equal.py`（块归属/去重/缺失等权/
  top30 并列/BH 闸门）
- 复现：
  ```bash
  python scripts/audit_node2_combination_ladder.py --stage block-equal \
      --json data/_replay/node2_combination_block_equal.json
  ```
  冒烟：`--max-days 5`（只验管线，不作读数）。
- 运行前代码锚点：`b996be7`（2026-11-17）；运行后报告记录 `generated_at`、运行时长与结果摘要。

> **运行后口径更正（2026-11-17，用户裁决）**：Node 2 只看高收益板块召回
> （recall@30 / 配对差）；本预注册 §3.3 的 top5 条件属于 Node 6 候选层，
> 不再作为 Node 2 的通过/否决条件。冻结正文与运行读数保留，不重写；
> Node 2-only 重读见报告 §0.1。
