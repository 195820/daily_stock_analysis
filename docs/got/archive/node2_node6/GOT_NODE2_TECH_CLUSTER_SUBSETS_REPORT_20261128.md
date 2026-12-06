# GOT Node 2 经典技术因子聚簇 + 代表因子全子集报告（2026-11-28）

> ⚠️ **口径退役（2026-11-29）**：本报告主指标 `quiet8`、次级 `raw ret5 top30`
> 均已退役，只能作历史诊断/对照，**不得再作为主 Y**。正式唯一目标是
> `Y_high = 每日 U5 top30`；正式 gate 是 `Y_high & S & T`。

- 日期：2026-11-28
- 状态：**executed_exploratory**
- 预注册：`GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md`
- 产物：`data/_replay/node2_tech_cluster_subsets.json`
- 生产零改动

## 0. 直接回答

25 个经典技术因子 → 训练段聚 8 簇 → 每簇 1 个代表 → **255 个非空子集**。

主指标 **T+5 quiet8 recall@30**：

- ma60 OOS：**21.65%**（90 个容量日）
- 最好子集：`trend_r2_20 + aroon_osc25 + donchian20`
  - OOS **19.69%**
  - 比 ma60 **−1.97pp**
  - CI **[−8.95,+5.70]**
  - top20 BH q **0.9715**
- **255 个子集的 OOS Δ 全部为负**；最差 **−17.72pp**
- **0/255 过闸**。

次指标 T+5 top30 recall@30：

- ma60 OOS：20.54%
- 最好子集：15.48%，−5.06pp

结论：**这批经典技术因子的代表因子等权子集，在 T+5 召回上没有超过 ma60；全部劣化。**

## 1. 口径

| 项 | 值 |
|---|---|
| 截面/标签 | `node2_single_ranking_dataset.npz` |
| 主标签 | `quiet5`（T+5 收益 ≥8% 且无单日 ≥4% 暴涨） |
| 容量日 | `1 ≤ |P_t| ≤ 30`；`recall@30=|P_t∩top30|/|P_t|` |
| 次标签 | T+5 收益 top30 → recall@30 |
| train | 2024-07-17～2025-12-31（356 日） |
| OOS | 2026-01-05～2026-11-02（199 日） |
| K | 30 |
| 因子 | 25 个经典技术因子 |
| 聚簇 | 训练段日截面 Spearman 平均相关，average linkage，固定 8 簇 |
| 代表 | 训练段 mean IC 最高；覆盖率/tie-break |
| 子集 | 8 个代表，2^8−1=255；等权 mean；无权重学习 |

PCA/聚簇/代表选择只用训练段；OOS 不参与。

## 2. 8 个代表

| 簇 | 代表 | 成员 | 训练 IC | 覆盖率 |
|---:|---|---|---:|---:|
| 1 | `trend_r2_20` | trend_r2_20, efficiency_20 | +0.0296 | 1.000 |
| 2 | `high52_prox` | high52_prox, maxdd60, ulcer20 | +0.0494 | 0.585 |
| 3 | `aroon_osc25` | aroon_osc25, trix12, pvt_slope20 | +0.0015 | 0.994 |
| 4 | `donchian20` | rsi14, kdj_j9, cci20, willr14, mfi14, dmi_spread14, donchian20, cmo14, uo, force13, vwap_dev20, clv5 | +0.0279 | 1.000 |
| 5 | `cmf20` | cmf20 | +0.0279 | 1.000 |
| 6 | `vrsi14` | vrsi14 | −0.0134 | 1.000 |
| 7 | `realized_vol20` | realized_vol20, downside_vol20 | −0.0439 | 1.000 |
| 8 | `gap5` | gap5 | −0.0184 | 1.000 |

## 3. 最好与对照

| 子集 | T5 quiet OOS | Δ vs ma60 | CI95 | q_BH | T5 top30 OOS |
|---|---:|---:|---|---:|---:|
| 3,4,5 代表 | 19.69% | −1.97 | [−8.95,+5.70] | .9715 | 15.48% |
| 1,2,3,4 | 17.97% | −3.69 | [−10.84,+3.49] | .9715 | 14.94% |
| 1,3,4,6,8 | 17.93% | −3.72 | [−11.71,+4.06] | .9715 | 14.24% |
| 1,3,6 | 17.29% | −4.36 | [−12.58,+4.60] | .9715 | 14.54% |
| 2,3,4 | 17.25% | −4.40 | [−12.00,+4.47] | .9715 | 13.89% |
| **ma60** | **21.65%** | — | — | — | **20.54%** |

完整 255 行见 JSON。

## 4. 解释

- **最好子集仍低于 ma60 1.97pp**，CI 跨 0，q≈0.97。
- **所有 255 个子集 OOS Δ 全部为负**；不是“没显著”，是点估计也全输。
- 经典技术因子的代表组合没有超过 ma60；这不是“因子方向反了”的单点问题，
  而是等权代表组合整体弱于 ma60。
- 簇 4 把 RSI/KDJ/CCI/WR/MFI/DMI/Donchian/CMO/UO/Force/VWAP/CLV
  12 个高度相关因子压成一个代表 `donchian20`；这符合“去重”目标，但也意味着
  很多经典指标没有独立进入组合。
- 簇 6/7/8 代表训练 IC 为负；仍按预注册保留，不做 OOS 翻符号。
- ma60 仍是最强单因子；T+5 quiet8 与 T+5 top30 两种口径结论一致。

## 5. 两阶段统计

- 255 个子集全部计算 OOS 点估计；
- 只对点估计 top20 做 block bootstrap / BH；
- `q_BH` 是**探索性 top20 口径，不是 255 全族**；
- 其余 235 个子集只报点估计，不报 CI/q。
- 即便只对 top20 做 BH，也没有一个 q<0.10。

## 6. 判定

- **stop_no_tech_cluster_increment**。
- 不切生产；不进 shadow；不改 `_pre_rank_features`。
- 不在同一 OOS 上继续：调簇数、换代表、翻符号、挑子集、学权重。
- 若继续，必须用未参与本轮选择的新数据/前瞻窗口，另写确认性预注册。

## 7. 限制

- 2026 OOS 已被前序研究看过；本轮又筛 255 个子集，选择偏差仍在。
- 25 个经典因子只覆盖价量技术面；无基本面/资金/情绪/行业中性化。
- 8 簇固定；代表由训练 IC 选择；簇 4 的大合并使“代表”不等于“最优指标”。
- 板块级 OHLCV 无个股换手率/流通股本/盘口；部分指标只能做板块代理。
- 等权子集不回答最优权重；不做顺序 forward/λ。
- T+5 quiet8 与生产 U5 top30 不同；两者都报，但闸门只看 T+5 quiet8。

## 8. 复现

```bash
D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe \
  scripts/audit_node2_tech_cluster_subsets_npz.py \
  --json data/_replay/node2_tech_cluster_subsets.json
```
