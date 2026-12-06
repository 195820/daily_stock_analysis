# GOT Node 2 ma60 + c_ma20 锚定 + 其它簇单因子 λ 预注册（2026-11-27）

- 日期：2026-11-27
- 状态：**executed_exploratory**；已跑，见
  `GOT_NODE2_MA60_CMA20_STACK_REPORT_20261127.md`；不切生产
- 性质：offline / exploratory；**不切生产、不改 `_pre_rank_features`、不写 DB/归档**
- 上游：
  - `GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_REPORT_20261127.md`
  - `GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_PREREGISTRATION_20261127.md`
  - `GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md`

## 0. 问题

Stage 1 的 `c_ma20_bias`（λ=0.1）属于 V3 簇 6。本阶段只回答：

> 在 **冻结的 base = ma60 + 0.1 × c_ma20_bias** 上，逐个加入 **一个**
> 非簇 6 因子并扫 λ，是否有因子能继续抬高同 K、同 OOS 的 top30 召回？

这是 **stage-2 single-factor increment**，不是：

- 不重新调 base 的 λ；
- 不把多个其它簇因子同时加入；
- 不做簇均值、不做 9 簇 logistic、不做全组合搜索；
- 不重新挑 `c_ma20_bias`，它已由 stage 1 冻结。

## 1. 冻结数据与目标

| 项 | 冻结值 |
|---|---|
| 数据 | `data/_replay/node2_single_ranking_dataset.npz`（`_load_data()`） |
| 因子 | `WEIGHTED_KEYS` 47；方向已调整；缺失 0.5 |
| 主 target | `u5_top30` |
| K | **30** |
| train | 2024-07-17～2025-12-31，356 日 |
| CV 可用段 | `train_days[:-5]`，351 日；CV 最后日 2025-12-24 |
| CV 标签末端 | 2025-12-31（以 000905.SH 指数日历为准；valid-day 交叉校验） |
| OOS | 2026-01-05～2026-11-02，199 日 |
| 成本 | 0.2%，仅 secondary net；不参与闸门 |
| S/T | 不接入 |

## 2. 冻结 base

```text
base = (x_ma60 - 0.5) + 0.1 * (x_cma20_bias - 0.5)
```

- `c_ma20_bias` 是 stage 1 的过闸因子，λ=0.1 已冻结；
- **不重新选 base λ**，不因 stage 2 的 OOS 改 base；
- 候选因子的单臂：

```text
score(λ) = base + λ * (x_f - 0.5)
λ ∈ {0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0}
```

- λ=0 表示“不加该因子”；
- 只允许 λ≥0；不翻符号；
- 每日 top30；并列按 code 升序。

## 3. 候选：V3 非簇 6 因子

从 V3 `final.cluster_members` 取簇 1/2/3/4/5/8/9/10，共 **17** 个：

```text
簇1: b_ambush_low_position_60, c_reversal_5
簇2: b_ambush_accumulation_score, b_ambush_composite_4d,
     b_bb_width_pct, b_vol20, c_atr14_pct
簇3: b_vcv20
簇4: c_pv_corr_20
簇5: b_launch_breadth_level, breadth_price_divergence_20,
     breadth_price_divergence_5, breadth_ratio_mom_10, breadth_ratio_mom_5
簇8: b_ambush_probe_score
簇9: b_launch_trigger
簇10: d_adx14
```

- `b_vol20` / `c_atr14_pct` 预先标记为风险/低波代理；若过闸只作风险诊断。
- 不因 stage 1 的 OOS 结果剔除候选；17 个全部测。
- **簇 6 的其它 29 个因子不在本阶段主家族**；避免把同一大簇的近重复因子反复加入。
  这一选择由簇结构预先决定，不按 OOS 挑。

## 4. CV：只用训练段选 λ

- 4 折位置 40/55/70/85%，验证 15%；`tr_days=cv_days[:cut-5]`，
  `val_days=cv_days[cut:end]`。
- `cv_days=train_days[:-5]`；最后 5 个训练日因 T+5 标签伸入 2026 而整体排除。
- T+5 标签末端用 **000905.SH 指数日历**；同时与 valid-U5-day 索引交叉校验，
  不一致直接 fail。
- λ 选择：验证段逐日 precision@30 的均值；并列取较小 λ。
- 每个候选因子独立选 λ；OOS 不参与选择。
- 不拟合额外权重；base 权重固定 0.1。

## 5. OOS 与闸门

- 每个候选只跑 CV 冻结的 λ；**不在 OOS 上扫 λ**。
- 主配对基线是 **base**（不是 ma60）：
  `Δ_t = precision_candidate(t) − precision_base(t)`。
- 每日 top30；U5 下 precision@30 = recall@30。
- `block_bootstrap_stats`：块长 5，2000 次，seed 42；记录 mean/CI/p_gt0/p_lt0。
- 17 个候选的 `p_gt0` 一次 BH-FDR；q_BH。
- 主闸门（全满足）：
  1. λ_selected > 0；
  2. Δ > 0；
  3. CI95 下界 > 0；
  4. BH q < 0.10。
- secondary（描述，不参与闸门）：
  - Δ vs ma60（stage 1 baseline）；
  - full/OOS top30 net；
  - rankIC；
  - 按簇分组。

## 6. 判定、停止与解释

- **无因子过闸**：
  - 记录“在 c_ma20 锚定上，非簇6单因子无增量”；
  - 停止 stage 2，不再扫簇6其它因子、不扩 λ、不翻符号。
- **有因子过闸**：
  - 只标记“值得下一轮独立/前瞻确认”；
  - 不自动改生产；不进 shadow；不改 base λ；
  - 下一轮必须使用未参与本轮选择的数据。
- **风险因子过闸**：只作风险诊断，不能作为生产 alpha。
- **解释限制**：
  - stage 1 的 c_ma20 已使用过同一 OOS；stage 2 也是 exploratory，不是确认性；
  - 17 个候选 + λ CV 选择有多重比较风险；
  - 若 stage 2 通过，不能把 stage 1+2 的组合回读成“已经确认”。

## 7. 产物

- 脚本：`scripts/audit_node2_ma60_cma20_stack.py`（本预注册后创建/执行）
- JSON：`data/_replay/node2_ma60_cma20_stack.json`
- 报告：`docs/got/plans/GOT_NODE2_MA60_CMA20_STACK_REPORT_20261127.md`

JSON 至少包含：

```text
meta: status, dataset_sha256, factors_sha256, base, base_lambda,
      train/cv/oos windows, cv_label_end, calendar_source, n_candidates
per_factor: key, cluster, risk_proxy, lambda_selected, cv_mean_precision30,
            cv_grid, full/train/oos precision, delta_vs_base_pp,
            ci95_pp, p_gt0, q_bh, delta_vs_ma60_pp, net, rank_ic
summary: tested, pass_count, pass_factors, decision
```

- 运行前：本文件保持 `preregistered_not_run`。
- 运行后：只回填读数，不改变 base λ、候选集、λ 网格、OOS、K、BH 家族。
- 生产零改动。
