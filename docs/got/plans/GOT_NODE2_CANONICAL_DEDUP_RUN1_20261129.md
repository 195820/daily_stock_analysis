# GOT Node 2 canonical 去重/聚簇 第 1 次运行：S0 中止记录（2026-11-29）

- 状态：**aborted_unregistered_mirror**（按 v2 冻结方法，S0 触发）
- 方法：`GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md`（v2）
- 脚本：`scripts/audit_node2_canonical_dedup.py`
- JSON：`data/_replay/node2_canonical_dedup.json`
- 性质：offline / train-only；未读 OOS、未读任何收益字段；生产零改动

## 1. S1 结果：85 入宇宙，4 出局

与预登记后果**逐项一致**：

| 出局因子 | 原因 |
|---|---|
| `b_launch_trigger` | median minority 0.003；minority 日占比不足 |
| `high52_prox` | lead 228 > 100；可用日 < 250 |
| `w_fib_retrace` | lead 缺失；post_cov < 0.80；minority 退化 |
| `v_breakout_quality` | median minority ≈0.02；minority 日占比不足 |

- 入宇宙 **85**（预算 84–85；`z_div_bottom` 通过 90% 日条件）
- burn-in `L=97`（`maxdd60`），相关窗口 **259 日**
- S1 覆盖 47+25+11+6=89；47 未整体入选，符合方法 §3.1

## 2. S2 结果：3 个语义合并生效

| canonical_id | 成员 | 单位数 |
|---|---|---:|
| `mom20_cs` | `b_rrg_ratio_20` ≡ `e_market_rs_20` | 85→82 |
| `realized_vol_20` | `b_vol20` ≡ `realized_vol20` | |
| `price_position_20` | `b_launch_price_position_20` ≡ `donchian20` | |

## 3. S0 中止：未注册强镜像

| 对 | ρ̄ | 是否注册 |
|---|---:|---|
| `c_ma10_bias` ↔ `c_reversal_5` | **−0.900863** | 否 |

按 v2 §S0：`ρ̄ ≤ −0.90` 且不在 `mirror_registry` → **abort**。脚本写 JSON 后退出 2，未进入 S3/S4/S5。

### 诊断

- `c_ma10_bias = close/MA10 − 1`（10 日窗口）
- `c_reversal_5 = −mom5`（5 日窗口）
- 二者**不是公式镜像**：窗口不同，不是同一构念的符号翻转。
- 负相关是机械的：价格远离 10 日均线时，近 5 日收益通常为正 → 反转分通常为负。
- `d = 1 − |ρ̄| = 0.0991`，恰好落在 τ=0.90 的聚类边界内（d≤0.10）。
  也就是说：S4.3 的极性核心本来是为这种“同维度、相反假设”准备的，
  但 S0 的 −0.90 中止阈值在它之前把流程拦下了。

这是 v2 设计的**内部张力**：S0 的 −0.90 既想抓“符号 bug”，又覆盖了“不同构念的强负相关”。
真正的符号 bug 应接近 −1.0（同一构念被翻转），而不是 −0.90 的两条不同公式。

## 4. 未运行的部分

- S3 统计同一性、S4 聚簇/极性核心、S5 bootstrap/ARI、敏感性：**均未运行**。
- 没有任何聚类结果、没有稳定性读数、没有 OOS 读数。

## 5. 待裁定（三选一）

| 选项 | 内容 | 评价 |
|---|---|---|
| **A（建议）** | 方法升 v3：S0 只对 **ρ̄≤−0.99 未注册**中止；[−0.90,−0.99] 记为 `competing_pairs` 并继续，交给 S4.3 极性核心 | 与 S3 identity 阈值 0.995 对齐；“强负相关但不同构念”不再被误判为符号 bug。属**看到 S0 读数后的方法修订**，必须在文档披露后重跑 |
| B | 保持 v2 冻结：本轮到此为止，报告 abort，不做聚簇 | 最保守；但 canonical 宇宙仍未得到 |
| C | 把该对登记为“有意镜像” | 不推荐：窗口不同、非公式镜像；属看到数据后再声明“有意”，违反 S2 纪律 |

## 6. 验证

- 数据集 sha256：`11cf21fa…bd0e`，与运行后重算一致（排除文件漂移）。
- 方法 sha256 已记录在 JSON `meta.method_sha256`。
- S1 出局 4 项与预注册逐项一致；无目标字段访问。
- 中止 JSON 的 `s1` 仅含 admitted/excluded（完整 metrics 未写入）；
  脚本已补 abort 分支的 `s1.metrics` / `s2` 落盘，选项 A 重跑时会写全。
