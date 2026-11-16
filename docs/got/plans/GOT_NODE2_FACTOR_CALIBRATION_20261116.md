# GOT Node 2 因子校准实验报告（2026-11-16）

> 性质：**只读离线实验 + 判定**。主证据来自 `data/_replay/board_ohlcv_cache.json` 全宇宙（344 板/日），
> 不碰生产归档、不改生产参数。关联：审计 [`GOT_NODE2_FACTOR_AUDIT_20261116.md`](GOT_NODE2_FACTOR_AUDIT_20261116.md)、
> 计划 `.qoder/plans/Node2因子校准与Node6闸门清理_c80d9a3c.md`、`docs/got/verification.md` 2026-11-16 节。
> 提交锚点：Phase 0 `92d77d3`（82 文件，node2 相关 7 文件 194 passed）；Phase 1/2 `7d5066f`；
> Phase 4 + time_weight 缺省关闭 `3c14b0d`（受影响 13 文件 297 passed）。

## 0. 结论摘要

1. **beta 判别力不足（57 日窗；纯 beta 解释不充分）**：Q5−Q1 负 spread 集中在**上涨日**（T+5/10/20 分别为
   −0.96% / −2.43% / −1.30%，CI95 下界全部 < 0），下跌日不显著（−0.20% / −0.83% / −1.39%，
   CI95 全部含 0）。强度因子不是「高 beta 在跌市补跌」，更像「上涨日追高后的短期反转」。
2. **不是全因子反向（57 日窗）**：T+5 `price_momentum` IC +0.014（[−0.076, +0.093]）、
   `breadth_health` −0.034（[−0.104, +0.046]）均无信号；`turnover_expansion` −0.111
   （[−0.174, −0.044]）与 `relative_strength` −0.096（[−0.193, −0.004]）为负。
   **TE 是头号嫌疑（待扩史 FDR 复核）**；审计 P0 原假设「PM+RS 合占 0.55 权重拖累」只成立
   一半：RS 拖累、PM 不拖累。Phase 5 扩史 OOS 中 TE IC ≈ 0（+0.0004），见 §11。
3. **所有权重臂未过闸门**：`baseline` / `no_te` / `no_te_rs` / `pm_only` / `bh_only` / `inverse`
   的 top3/top5 超额 CI95 下界**全部 < 0**（T+5/T+10/T+20）。按计划 Phase 2 验收闸门
   （CI95 下界 > 0）→ **不进入 Phase 3 新分布基线、不进 shadow、不切生产**。
4. **time_weight 排序权显著为负**：`strength × time_weight` 相对纯 strength 的 paired 超额
   top1 −1.84%（CI [−3.18%, −0.58%]）、top5 −0.37%（[−0.66%, −0.06%]）、top3 −0.49%
   （[−1.04%, +0.01%]，边缘）。已加 `GOT_NODE2_TIME_WEIGHT_RANKING`（缺省 0 = 关闭；`=1` 回滚旧行为）；
   代理相位链不代表生产相位分布，生产锚链复验后再评估恢复。
5. **launch 车道（P1 回调兜底）降级观察**：本窗口代理链 T+5 前向超额全集合 −0.74%
   （CI [−2.09%, +0.78%]）、top1 −1.27%（[−2.80%, +0.52%]）、top3 −0.67%（[−2.03%, +0.84%]），
   无正向证据；叠加 P1 未过 BH-FDR → 按计划 Phase 2 降级为观察：不进选股池、不进主线分组，
   `lane_hint=launch` 仍保留在诊断/归档。代理链与 1c 同源（冷启动/无 prev_trend/99.7% 权重 <1），
   launch 成员是代理相位，不等同生产 lane 成员。
6. **LLM 直判不过闸**：K=30 短名单、匿名 listwise、temperature 0、3 框架（neutral/bull/bear）
   × 57 日 = 171 次调用；三臂 top3 超额 −0.28% / −0.32% / −0.46%，CI95 全部含 0，与
   `universe`（−0.33%）打平、bear 更差；短名单等权 null 为 −0.43% → LLM 相对随机仅
   +0.1–0.2pp（不显著）。结论：排名器不是 alpha 来源，负 alpha 来自短名单/因子本身。

## 1. 方法与复现

```bash
cd /e/daily_stock_analysis
P=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe

# 1a regime split（T+5 / T+10 / T+20）
$P scripts/backtest_node2_v2_universe.py --window 2026-08-01~2026-11-30 --regime-split \
    --json data/_replay/node2_v2_universe_backtest_h5_regime.json
$P scripts/backtest_node2_v2_universe.py --window 2026-08-01~2026-11-30 --forward-days 10 --regime-split \
    --json data/_replay/node2_v2_universe_backtest_h10_regime.json
$P scripts/backtest_node2_v2_universe.py --window 2026-08-01~2026-11-30 --forward-days 20 --regime-split \
    --json data/_replay/node2_v2_universe_backtest_h20_regime.json

# 1b 单因子归因 + 权重臂 gate
$P scripts/audit_node2_single_factor.py --window 2026-08-01~2026-11-30 \
    --forward-days 5,10,20 --json data/_replay/node2_single_factor_audit.json

# 1c time_weight 对照臂 + launch 车道前向
$P scripts/audit_node2_time_weight_ab.py --window 2026-08-01~2026-11-30 \
    --forward-days 5 --json data/_replay/node2_time_weight_ab_h5.json
```

共同口径：候选 = 缓存全量板块（median 344/日）；收益 T+1 open → T+h close；基准 = 同日全宇宙
等权；显著性 = 日期簇 bootstrap CI95（固定 seed 42）；因子 ≤ t，收益 t+1..（无前视）。
1c 相位链预热 120 个交易日（2026-01-30 起），生产 `transition_lifecycle` / `lifecycle_weight`。

## 2. 1a：regime 涨跌分组（beta vs 反转）

`up = 当日基准 > 0`；`down = 基准 ≤ 0`（含平盘，样本极少）。spread = Q5（最强 20%）− Q1（最弱 20%）。

| 持有 | 组 | 天数 | 基准均值 | Q1 超额 | Q5 超额 | spread | spread CI95 | spread 胜率 | IC | IC CI95 |
|---|---|---|---|---|---|---|---|---|---|---|
| T+5 | up | 25 | +2.17% | +0.48% | −0.48% | **−0.96%** | **[−1.98%, −0.11%]** | 32.0% | −0.111 | [−0.203, −0.022] |
| T+5 | down | 32 | −2.50% | +0.09% | −0.11% | −0.20% | [−1.13%, +0.71%] | 40.6% | −0.047 | [−0.161, +0.061] |
| T+10 | up | 16 | +2.04% | +1.41% | −1.02% | **−2.43%** | **[−4.49%, −0.79%]** | 18.8% | −0.217 | [−0.334, −0.108] |
| T+10 | down | 37 | −3.04% | +0.28% | −0.55% | −0.83% | [−2.22%, +0.44%] | 37.8% | −0.087 | [−0.193, +0.017] |
| T+20 | up | 15 | +2.28% | +0.53% | −0.77% | **−1.30%** | **[−2.78%, −0.06%]** | 33.3% | −0.126 | [−0.223, −0.042] |
| T+20 | down | 29 | −5.69% | +0.50% | −0.89% | −1.39% | [−3.34%, +0.43%] | 41.4% | −0.090 | [−0.200, +0.013] |

**判定**：按审计 §7 判定表，既不是「仅下跌日显著负」（beta），也不是「涨跌日均显著负」（真反转），
而是**只有上涨日显著负**。beta 解释被证伪；证据形态是「上涨日追高强度 → 短期反转」。T+20 下跌日
spread 点估计与上涨日同量级（−1.39% vs −1.30%）但 CI 宽（n=29），不能排除弱 beta 成分；三个窗口
的联合读数更支持联动反转/追高失败，而不是单向 beta。

**附带读数（universe top3 超额）**：T+5 up −0.90% [−2.11, +0.36] / down +0.11% [−0.76, +1.01]；
T+10 up +0.05% [−3.07, +3.70] / down −0.15% [−1.31, +0.99]；
T+20 up **−2.97% [−5.24, −0.23]** / down **−2.39% [−4.36, −0.29]**。
头部 top3 在 T+20 两组均显著负，说明持有期拉长后反转/基准下行同时作用，不能只用 regime 择时解释。

## 3. 1b：单因子归因（审计 P0）

### 3.1 因子 IC 与 Q1/Q5 分组超额

| 持有 | 因子 | IC | IC CI95 | Q1 最弱 | Q3 | Q5 最强 |
|---|---|---|---|---|---|---|
| T+5 | `price_momentum` | +0.014 | [−0.076, +0.093] | −0.16% | +0.09% | −0.00% |
| T+5 | `turnover_expansion` | **−0.111** | **[−0.174, −0.044]** | +0.48% | −0.11% | −0.33% |
| T+5 | `relative_strength` | **−0.096** | **[−0.193, −0.004]** | +0.24% | +0.07% | −0.35% |
| T+5 | `breadth_health` | −0.034 | [−0.104, +0.046] | +0.30% | −0.16% | −0.04% |
| T+5 | `composite` | **−0.075** | **[−0.153, −0.001]** | +0.27% | −0.05% | −0.27% |
| T+10 | `price_momentum` | −0.061 | [−0.148, +0.027] | +0.17% | +0.11% | −0.38% |
| T+10 | `turnover_expansion` | **−0.146** | **[−0.222, −0.071]** | +0.76% | −0.06% | −0.71% |
| T+10 | `relative_strength` | −0.078 | [−0.160, +0.003] | +0.22% | +0.21% | −0.54% |
| T+10 | `breadth_health` | −0.048 | [−0.123, +0.025] | +0.52% | −0.29% | −0.01% |
| T+10 | `composite` | **−0.127** | **[−0.204, −0.042]** | +0.63% | −0.03% | −0.69% |
| T+20 | `price_momentum` | −0.082 | [−0.166, +0.007] | +0.02% | +0.27% | −0.86% |
| T+20 | `turnover_expansion` | **−0.119** | **[−0.178, −0.056]** | +0.95% | −0.17% | −0.82% |
| T+20 | `relative_strength` | −0.019 | [−0.097, +0.059] | +0.07% | +0.11% | −0.50% |
| T+20 | `breadth_health` | −0.051 | [−0.139, +0.038] | +0.65% | −0.44% | +0.02% |
| T+20 | `composite` | **−0.103** | **[−0.176, −0.028]** | +0.51% | −0.07% | −0.85% |

**归因结论**：负 IC 不是「全因子反向」——`price_momentum` 在 T+5 甚至微正，`breadth_health`
三窗口均不显著；`turnover_expansion`（三窗口显著负）与 `relative_strength`（T+5 显著负、T+10
边缘）是主要拖累。`turnover_expansion` 在 Node 6 短名单融合中不直接参与（只经 `strength_score`
稀释到约 6%），因此它对最终排序的显性权重很小，却是最稳定的负信号——说明问题在因子本身，
不是 Node 6 权重配置。

### 3.2 drop-one composite IC（剔除单因子后重归一化）

| 持有 | drop `price_momentum` | drop `turnover_expansion` | drop `relative_strength` | drop `breadth_health` |
|---|---|---|---|---|
| T+5 | −0.125 [−0.205, −0.050] | −0.042 [−0.123, +0.038] | −0.046 [−0.119, +0.023] | −0.078 [−0.159, −0.004] |
| T+10 | −0.140 [−0.224, −0.060] | −0.084 [−0.160, +0.000] | −0.116 [−0.189, −0.034] | −0.129 [−0.208, −0.043] |
| T+20 | −0.092 [−0.163, −0.025] | −0.072 [−0.152, +0.010] | −0.120 [−0.196, −0.037] | −0.095 [−0.165, −0.021] |

read：剔除 `turnover_expansion` 改善最一致（T+5/T+10/T+20 IC 向 0 收敛，T+5/T+20 CI 含 0）；
剔除 `price_momentum` 反而使 IC 更负（0.30 权重在稀释更差的 TE/RS）。`relative_strength`
在 T+5 剔除有益、T+20 剔除有害，方向不稳定。

### 3.3 权重臂 gate（Phase 2 验收）

候选权重：`baseline` = 生产 0.30/0.25/0.25/0.20；`no_te` 剔除量能；`no_te_rs` 仅 PM+BH；
`pm_only`；`bh_only`；`inverse` = baseline 最低 k。超额 = 组均值 − 同日基准，日期簇 CI95。

| 臂 | T+5 top3 | T+5 top5 | T+10 top3 | T+10 top5 | T+20 top3 | T+20 top5 |
|---|---|---|---|---|---|---|
| `baseline` | −0.33% [−1.11, 0.44] | −0.21% [−0.93, 0.48] | −0.09% [−1.37, 1.27] | +0.14% [−1.02, 1.39] | **−2.59% [−4.10, −0.88]** | **−1.83% [−3.32, −0.26]** |
| `no_te` | −0.57% [−1.45, 0.32] | −0.62% [−1.43, 0.19] | +0.14% [−1.34, 1.58] | −0.02% [−1.21, 1.14] | **−2.32% [−3.92, −0.61]** | **−1.72% [−3.30, −0.09]** |
| `no_te_rs` | +0.03% [−0.79, 0.83] | −0.06% [−0.79, 0.66] | +0.55% [−0.95, 2.11] | +0.20% [−1.10, 1.61] | −1.63% [−3.26, +0.02] | **−1.81% [−3.40, −0.33]** |
| `pm_only` | +0.37% [−0.52, 1.23] | +0.25% [−0.54, 1.03] | +0.42% [−1.05, 1.96] | +0.18% [−1.03, 1.40] | **−2.89% [−4.67, −1.06]** | **−2.34% [−3.76, −0.82]** |
| `bh_only` | −0.25% [−0.87, 0.36] | −0.19% [−0.89, 0.47] | −0.14% [−1.03, 0.76] | +0.29% [−0.59, 1.23] | −0.39% [−1.80, 1.01] | −0.02% [−1.44, 1.29] |
| `inverse` | +0.26% [−0.49, 0.96] | +0.23% [−0.40, 0.88] | +0.30% [−0.64, 1.36] | +0.15% [−0.79, 1.23] | −1.10% [−2.57, 0.19] | −0.97% [−2.15, 0.19] |

**gate 判定**：所有臂、所有窗口、所有 k 的 CI95 下界均 < 0 → **无新因子臂通过**；不迭代权重、
不切生产。`bh_only` 是唯一在 T+20 避免显著负的臂（−0.39% [−1.80, +1.01]），但 T+5/T+10 无正
超额，且宽度因子的经济含义弱，不足以单独立策略。

## 4. 1c：time_weight 对照臂

相位链：2026-01-30 ~ 2026-11-03（181 日，预热 120 日）；逐日 344 板重建
`transition_lifecycle` → `lifecycle_weight`。观测 19,652 次：均值 **0.5016**，`<1` 占比 **99.7%**；
两臂 top-k 不同的天数 102（57 天 × 3 个 k）。

| 臂 | top1 | top3 | top5 |
|---|---|---|---|
| `no_tw`（纯 strength） | −0.55% [−1.79, +0.66] | −0.33% [−1.11, +0.44] | −0.19% [−0.94, +0.49] |
| `with_tw`（× time_weight） | **−2.39% [−3.54, −1.15]** | **−0.82% [−1.49, −0.16]** | −0.56% [−1.19, +0.09] |
| paired `with_tw − no_tw` | **−1.84% [−3.18, −0.58]** | −0.49% [−1.04, +0.01] | **−0.37% [−0.66, −0.06]** |

**判定**：时间权重作为排序乘子在本窗口**显著负贡献**（top1/top5 paired CI 全 < 0，top3 边缘）。
`with_tw` 的机制是「把已进入 mature/decline 的高强度板块降权 → 留下仍健康的高强度板块」，
在强度本身反向的窗口里放大了追高失败。已加 `GOT_NODE2_TIME_WEIGHT_RANKING` 开关（缺省 0 = 关闭；`=1` 回滚旧行为）；
代理链 99.7% 权重 < 1 说明冷启动相位分布偏离生产，恢复前需生产 `prev_trend` 锚链复验。

## 5. launch 车道（P1 回调兜底）

本窗口代理链读数（**与 1c 同一冷启动代理链**：无生产 `prev_trend`、`overheat=normal`、
`score_drop=0`；launch 成员是代理相位，不等同生产 lane 成员），前向超额（T+5）：

| 集合 | 超额 | CI95 | 天数 |
|---|---|---|---|
| 全 launch 集合 | −0.74% | [−2.09%, +0.78%] | 30 |
| launch top1（按 strength） | −1.27% | [−2.80%, +0.52%] | 30 |
| launch top3（按 strength） | −0.67% | [−2.03%, +0.84%] | 30 |

既有证据：P1 参数搜索 t=2.64 / p=0.0082，BH-FDR 检验族 N=318 未通过（位次 49，临界 0.0077）；
**v1 AB 窗口**（`data/_replay/ab/launch_forward.md`，2026-09-02~10-30，33 日，legacy 桶口径）
enabled 全集合 T+3/T+5 日均超额 +0.58pp / +0.82pp（t=1.21 / 1.31），T+10 −0.10pp（t=−0.10），
top1 T+3 +1.19pp（t=2.07）——点估计为正但不显著，且不是 v2 连续相位链口径；
本窗口 v2 代理链读数为负（上表），两者都未过 CI/多重检验闸门。

## 6. Phase 2 判定与落地

1. **路径选择**：beta 路径（不改符号、按 regime 门控强度）**不成立**——负 spread 集中在上涨日，
   不是跌市 beta。反转路径成立但**只在上日样本显著**（T+5/10/20 的 up 组 n=25/16/15），
   样本过小且未做多重检验，**不翻因子符号、不建 regime 择时策略**。
2. **因子权重**：所有候选臂 gate 未过 → **不改 `STRENGTH_WEIGHTS`、不切生产、不进 shadow**。
   保留 `STRENGTH_FACTORS` / `PRE_RANK_FACTORS` 契约（Phase 0）供下一轮换因子零逻辑改动。
3. **time_weight**：新增 `GOT_NODE2_TIME_WEIGHT_RANKING`（缺省 0 = 关闭排序乘子；`=1` 回滚
   旧行为）；证据记录在 verification.md。代理链非生产相位分布，恢复需生产锚链复验。
4. **P1/launch 接线（降级观察）**：本窗口代理链全集合/top1/top3 前向超额均为负（CI 含 0），
   叠加 P1 未过 BH-FDR → 按计划「无正向证据」分支降级观察：
   - `aggregator._LANE_GROUPED` 只留 `mainline`，launch 走短名单 → `role="watch"`（只进 A6 语义聚合）；
   - `screener._extract_got_universe` 跳过 `lane_hint="launch"`，不进选股池；
   - `lane_hint=launch` / phase / diagnostics 仍保留，供观察与后续复验；
   - `is_mainline_lane("launch")` 词表不变（若未来恢复接线，DDE/保底口径不需二次改动）。
   该降级是「拿掉未证实的买入权限」，不新增闸门；复验判据：生产相位链下 launch 前向超额
   CI95 下界 > 0 后另行恢复。
5. **LLM 直判（Phase 4）**：三框架全部未过 gate（CI95 下界 < 0），与 `universe` 打平、
   bear 框架更差；不进入 shadow/生产。该结果支持「排名器/闸门栈复杂度不是 alpha 来源」，
   但不构成「闸门栈可删除」的直接证据（未做 Phase 3 消融）。

## 7. 边界

- 窗口 2026-08-01~11-30，57 个可回测日（T+10/T+20 因尾部不足 53/44 天），基准持续下行
  （−0.45% / −1.50% / −2.97%），结论对单边跌市敏感；上涨日样本仅 15–25 天。
- 板块指数层、等权、T+1 open→T+h close，未计成本；不含 A6 glue、Phase 2 漏斗、埋伏道、T1。
- 1c 相位链冷启动、`overheat_level` 固定 normal、`score_drop=0`，无生产 `prev_trend` 锚；
  权重分布（99.7% < 1）不代表生产。
- 多重检验：1b 的 4 因子 × 3 窗口、6 权重臂 × 2 k 未做 BH-FDR 校正；gate 判据是逐臂 CI 下界 > 0，
  未过即停，不涉及「挑一个看起来最好的」。
- Phase 4：单模型（`deepseek/deepseek-v4-flash`）、listwise 一次调用、57 日 × 3 框架；不含
  逐板打分/多模型对照，prompt 敏感性与模型差异未覆盖。

## 8. 产物

- `data/_replay/node2_v2_universe_backtest_h5_regime.json`
- `data/_replay/node2_v2_universe_backtest_h10_regime.json`
- `data/_replay/node2_v2_universe_backtest_h20_regime.json`
- `data/_replay/node2_single_factor_audit.json`
- `data/_replay/node2_time_weight_ab_h5.json`
- `data/_replay/node2_llm_direct/summary.json`（含 171 条 prompt/响应/映射归档；system 模板 hash
  `neutral f1e57cb6…` / `bull 95fe53cb…` / `bear 2839fa73…`）
- 脚本：`scripts/backtest_node2_v2_universe.py`（`--regime-split`）、
  `scripts/audit_node2_single_factor.py`、`scripts/audit_node2_time_weight_ab.py`、
  `scripts/audit_node2_llm_direct.py`

## 9. Phase 3 状态：未触发

Phase 3（node6 补偿闸门栈消融）的触发条件是「因子落地后，闸门阈值标定在旧分布上、证据过期」。
本轮 Phase 2 所有权重臂 gate 未过 → **因子分布未变**，闸门仍标定在同一分布上，证据未过期 →
**Phase 3 未触发**（条件不成立，不是跳过）。待下一轮新排序因子通过「top-k 超额 CI95 下界 > 0」
后，按计划 6 组对象（`OVERHEAT_ADMISSION_LIMIT` + `_compute_overheat_penalty`、
`_check_anti_top_buy`/`WAVE_LIFECYCLE_COEFF`、`_check_crowded_blacklist` + 家族 suppression、
`_run_ambush_gates`/`_check_accumulation_gate`/reservoir 晋升、regime jump、`attack_power`/仓位闸门）
做分组消融回测。Phase 4 不依赖该触发条件，独立执行（见 §10）。

## 10. Phase 4：LLM 直判对照臂

**方法**（`scripts/audit_node2_llm_direct.py`）：每交易日取 `_pre_rank_features` 的 K=30 短名单，
把 `strength_score` + 四维百分位（`STRENGTH_FACTORS`）喂给 LLM，一次调用要求输出 30 个匿名
label 的全排列（listwise，低于计划逐板 1700 次的预算）；`temperature=0`，prompt 版本
`node2-llm-direct-v2` + system 模板 `sha256` 冻结，标签按日期种子打乱、映射与 prompt/响应全量归档。
框架敏感性：neutral / bull / bear 三套 system 模板，差异仅一句框架提示。对照臂：同一短名单内
`strength` 排序（universe）与最低 strength（inverse）。

**核心结论（先于表格）**：短名单等权 null 为 −0.43% [−0.89, +0.06]，与所有排序臂同量级；
也就是说，在同一短名单内，规则 strength、逆向、LLM 三者的 top3 都与「随机 top-k 子集」的期望
统计不可分。负 alpha 来自**短名单构成（因子）**，不是排名层。这支持「排名器不产生 alpha」，
**不支持**「闸门栈冗余可删」——闸门本身没有被消融（Phase 3 未触发）。

审计口径：57 日 × 3 框架 = **171 次调用，invalid 0/171**；模型 `deepseek/deepseek-v4-flash`，
`temperature=0`；每条记录归档 `prompt_sha256` + `system_sha256`（三套 system 模板另在
`prompt_hashes` 冻结）。短名单等权 null 为事后按归档 panel 补算（随机 top-k 期望 = 短名单等权
均值）；脚本已加该臂，旧 run 的 summary 已补 `metrics.shortlist_eq` 与 `run_stats`。

**读数**（57 日，T+5；超额 = 组均值 − 同日全宇宙基准 −0.4488%）：

| 臂 | top1 | top3 | top5 |
|---|---|---|---|
| `universe`（短名单 + strength） | −0.55% [−1.79, +0.66] | −0.33% [−1.11, +0.44] | −0.19% [−0.94, +0.49] |
| `inverse`（短名单最弱） | −0.38% [−1.29, +0.52] | −0.46% [−1.18, +0.26] | −0.43% [−1.09, +0.22] |
| `shortlist_eq`（随机 top-k 期望 = 短名单等权） | −0.43% [−0.89, +0.06] | 同左 | 同左 |
| LLM neutral | −0.59% [−1.82, +0.64] | −0.28% [−1.10, +0.50] | −0.26% [−1.00, +0.43] |
| LLM bull | −0.48% [−1.68, +0.75] | −0.32% [−1.13, +0.44] | −0.16% [−0.94, +0.57] |
| LLM bear | −0.71% [−1.96, +0.49] | −0.46% [−1.36, +0.36] | −0.38% [−1.12, +0.36] |

**判定**：所有臂 CI95 含 0，**无臂通过「下界 >0」闸门** → 不进 shadow/生产。LLM neutral/bull 与
`universe` 同量级（±0.05pp），bear 更差（−0.46%），框架敏感性体现为叙事偏置噪声；相对短名单等权
null（−0.43%），LLM top3/top5 仅好 0.1–0.2pp、top1 更差，**本样本未检出 alpha（低功效）**。
负 alpha 的主要来源是**短名单/因子本身**（等权 30 板已 −0.43%），不是排名器。

**v1→v2 变更说明**：v1 输入漏掉 `turnover_expansion`（审计中唯一三窗口 CI 全 <0 的因子）；v2
改为喂全部 `STRENGTH_FACTORS` 四维，LLM 信息严格多于 Node 6 融合（后者不含 TE 直接项）。
因此 v2 仍未过闸的结论是**保守**的；若未来某版通过，需先归因是否由 TE 反转信息驱动。
prompt 版本与 system 模板 hash 随 v2 一并冻结（见 §8）。

## 11. Phase 5 更新（扩史复核，2026-11-16）

扩史报告：[`GOT_NODE2_PHASE5_REPORT_20261116.md`](GOT_NODE2_PHASE5_REPORT_20261116.md)；
预注册：[`GOT_NODE2_PHASE5_PREREGISTRATION_20261116.md`](GOT_NODE2_PHASE5_PREREGISTRATION_20261116.md)。

- 样本：缓存 581 日（2024-06-18 起）→ 复核 574 日（train 58 / OOS 516），无缺交易日。
- **本报告 §0–§10 的 57 日结论未在 OOS 复现**：
  - 上涨日负 spread：train −0.96% [−2.11,−0.06] → OOS +0.22% [−0.13,+0.57]；
  - TE 负 IC：train −0.120（FDR q=0.043）→ OOS +0.0004（q=0.751）；
  - composite IC：train −0.079（q=0.130）→ OOS +0.008（q=0.751）；
  - 所有权重臂 OOS top3 block CI 下界 <0，无臂过闸；`shortlist_eq` ≈0；
  - time_weight paired：train −0.82% [−1.58,−0.15] → OOS +0.08% [−0.30,+0.46]。
- 因此：**不翻符号、不改权重、不调 `PRE_RANK_K`、不触发 Phase 3**；
  `GOT_NODE2_TIME_WEIGHT_RANKING=0` 维持 provisional（生产锚链 A/B 检验无效力，复验期限延后）。
- 本报告保留为 **train 窗记录**；跨窗判定以 Phase 5 报告为准。
