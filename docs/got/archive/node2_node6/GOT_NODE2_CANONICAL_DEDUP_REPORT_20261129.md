# GOT Node 2 canonical 去重/聚簇报告（v3，2026-11-29）

- 状态：**structure_valid**
- 方法：`GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md`（v3；S0 修订见 §v3）
- 脚本：`scripts/audit_node2_canonical_dedup.py`
- JSON：`data/_replay/node2_canonical_dedup.json`
- 性质：offline / train-only；未读 2026 OOS、未读任何收益字段；生产零改动
- 首跑 S0 中止记录：`GOT_NODE2_CANONICAL_DEDUP_RUN1_20261129.md`

## 0. 一句话结论

> 89 个候选 → S1 入宇宙 **85** → S2 语义合并 **82** → S3 统计同一 **80** →
> τ=0.90 聚成 **71 组**（63 个单因子组，8 个多成员组，最大 3）。
> 结构稳定：bootstrap ARI median **0.909** / P10 **0.823**。
>
> **旧“72 因子压成 10 个代表、49 成员大簇”是固定 K=10 的产物；
> 在 |ρ|≥0.90 口径下，这个宇宙接近 71 维，不是 10 维。**

## 1. 运行参数

| 项 | 值 |
|---|---|
| train | 2024-07-17 ～ 2025-12-31（356 日） |
| burn-in L | **97**（`maxdd60`） |
| 相关窗口 | 259 日 |
| 相关性 | 日截面 Spearman，pairwise-complete，日等权 |
| 距离 | d = 1 − \|ρ̄\| |
| linkage / cut | average / d ≤ 0.10（τ=0.90） |
| bootstrap | 2000 次，seed 42，按日有放回等权 |
| 目标字段 | 未读取 |

## 2. S1：85 入宇宙，4 出局

| 出局 | 原因 | 预登记是否命中 |
|---|---|---|
| `b_launch_trigger` | median minority 0.003；minority 日占比不足 | 是 |
| `high52_prox` | lead 228 > 100；可用日 < 250 | 是 |
| `w_fib_retrace` | lead 缺失；post_cov < 0.80；minority 退化 | 是 |
| `v_breakout_quality` | median minority ≈0.02 | 是 |

预算 84–85，实际 **85**（`z_div_bottom` 通过 90% 日条件）。
47 未整体入选，符合方法 §3.1。

## 3. S2：3 个语义合并（85→82）

| canonical_id | 成员 | 代表 | 实测 ρ |
|---|---|---|---:|
| `mom20_cs` | `b_rrg_ratio_20` ≡ `e_market_rs_20` | `b_rrg_ratio_20` | **1.000** |
| `realized_vol_20` | `b_vol20` ≡ `realized_vol20` | `b_vol20` | **1.000** |
| `price_position_20` | `b_launch_price_position_20` ≡ `donchian20` | `b_launch_price_position_20` | **1.000** |

三组的实测相关都精确到 1.000，公式判同与数据一致。

## 4. S0：镜像审计

| 对 | ρ̄ | 处理 |
|---|---:|---|
| `c_reversal_5` ↔ `v_rs_mom5` | **−1.000** | 注册表内，记录继续 |
| `c_ma10_bias` ↔ `c_reversal_5` | **−0.900863** | 注册表外，**competing_pair**，记录继续 |

第二对是首跑中止的原因；v3 只把“中止线”从 −0.90 收紧到 −0.995，
[−0.995, −0.90] 交给 S4.3 极性核心。修订已在方法文档 §v3 披露。

## 5. S3：2 个统计同一（82→80）

| 代表 | 成员 | ρ_min | 性质 |
|---|---|---:|---|
| `breadth_ad_slope_20` | `breadth_ad_slope_20` ≡ `breadth_balance_20` | 0.996068 | AD 线 20 日变化/20 = 20 日均衡均值；跨 family 的公式同一 |
| `b_ad_slope_20` | `b_ad_slope_20` ≡ `cmf20` | 1.000000 | AD 斜率 vs Chaikin Money Flow 20 日归一化同一 |

S2 的公式表没有覆盖这两个跨 family 重复，S3 的相关性兜底抓到了。

## 6. S4：71 个冗余组

- 80 个 canonical 单元 → **71 组**
- 63 个单因子组；8 个多成员组：
  - 7 个二元组：`{breadth_ratio_mom_5, breadth_price_divergence_5}`、
    `{b_vol20, c_atr14_pct}`、`{c_ma5_bias, b_fast_3d_change}`、
    `{b_rrg_ratio_20, pvt_slope20}`、`{b_ma20_slope, trix12}`、
    `{c_ma20_bias, vwap_dev20}`、`{b_launch_price_position_20, willr14}`
  - 1 个三元组：`{c_ma10_bias, c_reversal_5, v_rs_mom5}`
- 最大组 **3**，没有 dominant concept
- `polarity_conflict`：**0**
- 主 composite 可用组：**71**

### C30 的极性处理

`{c_ma10_bias, c_reversal_5, v_rs_mom5}`：

- `c_reversal_5` ↔ `v_rs_mom5` = −1.000（**精确镜像**）
- `c_ma10_bias` ↔ `c_reversal_5` = −0.9009
- `c_ma10_bias` ↔ `v_rs_mom5` = +0.9009

极性核心取 `{c_ma10_bias, v_rs_mom5}`，**丢弃 `c_reversal_5`**。
这是目标无关的多数极性选择：不翻转、不硬选，反转腿不进入主 composite。

## 7. S5：稳定性

| 指标 | 值 |
|---|---:|
| ARI median | **0.909** |
| ARI P10 | **0.823** |
| ARI mean | 0.924 |
| 簇数 median | 71（P10 70 / P90 72） |
| identity 稳定性 | 1.000（2 对） |

闸门 median ≥0.70、P10 ≥0.50 → **通过**，状态 `structure_valid`。

## 8. τ 敏感性（仅诊断，不改主划分）

| τ | cut | 组数 | ARI vs 主划分 |
|---|---:|---:|---:|
| 0.85 | 0.15 | 68 | 0.768 |
| **0.90** | **0.10** | **71** | **1.000** |
| 0.95 | 0.05 | 77 | 0.461 |

τ=0.95 明显碎片化；τ=0.85 只多合并 3 组。主划分在合理扰动下不剧烈变化，
但“71”是 τ=0.90 的定义，不是自然常数。

## 9. 结论

**成立**

1. 89 个候选在 S1 后剩 **85**，其中 4 个是数据质量淘汰（与预登记逐项一致）。
2. 语义同一 3 组、统计同一 2 组；5 组重复共去掉 5 个单元，
   连同 S1 的 4 个质量淘汰，89→**80** 个 canonical 单元。
3. τ=0.90 下宇宙是 **71 个冗余组**，不是 10 个；最大组只有 3。
   **旧的 49/72 大簇是固定 K=10 的强制切分产物。**
4. 结构稳定（ARI 0.909/0.823）；唯一极性冲突组按预注册规则丢弃反转腿。
5. 全流程零目标、零 OOS；71 组结构在看到任何收益数字之前冻结。

**不能成立**

1. 不能把“71 组”当成 71 个独立 alpha：相关分组 ≠ 经济独立，也不等于都能带来增量。
2. 不能证明 71 组等权 composite 会跑赢 ma60；那是下一份评估预注册的单一假设。
3. 不能把 τ=0.90 当作“真实概念数”；τ=0.85/0.95 给出 68/77，说明它只是定义。
4. 2026 OOS 仍未用于本结果；确认需要新鲜窗口。
5. **生产实现依赖**：`cmf20`、`v_rs_mom5`（面板级）目前只在审计脚本里计算；
   接入评分前必须由生产因子代码提供，否则审计脚本会成为因子源。

## 10. 下一步

1. 评估预注册（监督层）：在 71 组 canonical 分数上拟合 `Y_high`，
   非负 L2 logistic + purged CV；71 组等权与 `c_ma60_bias` 只作 baseline；
   无子集枚举、无 2^71；2026 只作 `diagnostic_only`；
   确认窗口 = 2026-11-09 之后 ≥60 交易日或未参与选择的 walk-forward。
2. **不做“可解释”语义合并**：解释归 Node 6；71 组是去相关特征基，不是叙述材料。
3. 生产零改动；不进 shadow、不改 `_pre_rank_features`。

## 11. 验证

- `c_ma10_bias` ↔ `c_reversal_5` 独立复算：**−0.90086294**，与脚本一致。
- 三个语义合并的实测 ρ 均为 **1.000**。
- 数据集 sha256 与运行后重算一致。
- 只访问 npz 的 `codes` / `dates` / `x`；无目标字段。
- bootstrap 固定 seed=42；ARI 闸门通过。
- sklearn ARI 的 “unique classes > 50%” 警告是标签数≈样本数导致的提示；
  ARI 对标签取值不变，读数有效。
