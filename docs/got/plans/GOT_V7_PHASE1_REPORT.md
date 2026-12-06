# GOT v7 Phase 1 Discovery 体检报告

- 生成时间：2026-12-04 10:46:11
- 面板：`data\_replay\v7_panel.parquet`
- 发现期：`2024-11-25 .. 2025-12-31`
- 选样期：`2024-11-25 .. 2025-12-10`（255 日，embargo=15 日）
- 锁死 OOS 起点：`2026-01-01`（本次零读取）
- Gate 1：**FAIL**
- `force_arm1`：true

## 条件 ①（Family A/C 正交多头）

| 特征 | 最佳 H | D10 rank | 年化毛超额 | 子折为正 | 判定 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `peer_traction_1330` | 15 | 9 | -8.94% | 0/3 | FAIL |
| `ind_leader_spread_1330` | 15 | 9 | -10.19% | 0/3 | FAIL |
| `res_mom_20_5` | 15 | 9 | -5.33% | 0/3 | FAIL |
| `smart_money_q_15d` | 15 | 9 | -5.10% | 1/3 | FAIL |
| `vol_surge_ret_15d` | 15 | 10 | -14.24% | 0/3 | FAIL |
| `info_discreteness_20d` | 15 | 9 | -4.04% | 0/3 | FAIL |
| `path_eff_20d` | 15 | 9 | -4.95% | 0/3 | FAIL |

## 条件 ②（Family B 高压缩 × 温和冲击）

| H | 覆盖率 | 目标年化毛超额 | 阈值 | 子折为正 | 判定 |
| :---: | :---: | :---: | :---: | :---: | :--- |
| H10 | 12.52% | 2.74% | 7.56% | 3/3 | FAIL |
| H15 | 12.52% | 2.85% | 5.04% | 3/3 | FAIL |

## 冗余提示（|Spearman| > 0.70）

- `cost_anchor_cross_60d` vs `ret_surprise_1330`：+0.912
- `max_ret_20d` vs `vol_20d`：+0.860

## Gate 1 结论

- 条件 ①：FAIL
- 条件 ②：FAIL
- `selected_features`：空

## 备注

- OOS 行在加载后立即按 discovery_end 截断，选样另扣 max(H) embargo；本报告零 OOS 数字。
- 条件 ① 只在 `_orth`（对 ln_float_mv + 行业哑变量 + vol_20d 正交）上判定，原始值仅作对照；禁止用 D1 负尾过关。
- `smart_money_q_15d` 在所有排序前取负向（越低越好），其余 A/C 原向。
- 年化口径：H 日超额均值 × 252 / H；阈值 = 1.5 × 0.002 × 252 / H。
- Family B 压缩度按 `1 - 截面分位(squeeze ratio)` 聚合，即 squeeze 比值低 = 高压缩；冲击为三项截面分位均值。
- 静态 tdxhy.cfg 行业快照非历史 PIT，行业前视风险沿用面板披露。
- 相关性标记仅作提示，Phase 2 冻结前如需去冗余须显式预登记。
- 全程离线、零 LLM、零网络、未读取 .env。
