# GOT Node 2 新 Y 复合 — CV/Y 口径修正预注册（2026-11-27）

- 日期：2026-11-27
- 状态：offline / exploratory；**不切生产、不改 `_pre_rank_features`、不写 DB/归档**
- 上游审计：`GOT_NODE2_COMPOSITE_AUDIT_20261127.md`
- 原预注册：`GOT_NODE2_NEW_Y_COMPOSITE_PREREGISTRATION_20261127.md`
- 原报告：`GOT_NODE2_NEW_Y_COMPOSITE_REPORT_20261127.md`

## 0. 为什么重跑

原 `audit_node2_new_y_composite.py` 有两个口径问题：

1. **CV 无 purge/embargo**：U5 标签覆盖 T+1..T+5，原 `train_days[:cut]` 的最后
   5 个训练日标签会伸进验证日；最终 train/OOS 边界也未 drop 最后 5 日。
2. **Y 口径复用**：原脚本复用 full sample panel 的 `_load_data()` 的 U5 top30；
   “new Y”只是相对 V3 `quiet8` 新，相对 full sample 面板并非新 Y。原报告未把
   这个层级写清。

本修正版只改这两点，不改因子、不改簇成员、不搜索新因子、不调 S/T。

## 1. 目标（冻结）

同一 555 日、同一 `node2_single_ranking_dataset.npz` 行索引、同一 train/OOS：

| 目标 | 定义 | 用途 |
|---|---|---|
| `u5_top30` | 每日 U5 top30（U5 = 5 日超额 / 20 日波动 / √5） | **primary**；new Y |
| `quiet5` | T+5 绝对收益 ≥8% 且 T+1..T+5 无单日 close-to-close ≥4% | control；旧 V3 风格 |
| `abs5` | T+5 绝对收益 ≥8% | control；宽口径 |

- `u5_top30` 的 Y&S 沿用 full sample panel 的 `s` map；`quiet5`/`abs5` 不报 Y&S
  （没有为控件重算 S，避免伪造 gate）。
- 不把 `quiet5` 的 28.31% 与 `u5_top30` 的 16.68% 直接比较：窗口/容量不同。

## 2. 切分与 purge（冻结）

- Train：2024-07-17~2025-12-31；OOS：2026-01-01~2026-11-02。
- **Purge/embargo = 5 个交易日**（N=5）。
- 每折 CV：`train_days[:cut]` 中剔除最后 5 个交易日，验证为 `train_days[cut:end]`；
  验证段不参与训练。四折位置沿用 40%/55%/70%/85%，验证 15%。
- 最终模型：使用 `train_days[:-5]` 拟合，OOS 不参与任何选择。
- 代表选择：**嵌套在每折训练段内**；最终代表只在 `train_days[:-5]` 上选。
- 簇结构：固定复用 V3 `final.cluster_members`；这是旧 Y 结构，报告需注明。

## 3. 模型与评估（冻结）

- `cluster9`：9 簇成员等权均值 + 非负 logistic（L2，λ∈{0.01,0.1,1,10}）。
- `rep9`：9 个代表 + 非负 logistic；代表按训练段内 rank IC 选。
- 样本权重：全局类别平衡（正例总权重 0.5，负例总权重 0.5）。
- 每个 target 独立拟合、独立选 λ；不按 OOS 结果改。
- 主指标：precision@30、recall、rankIC、top30 raw net（扣 0.2%）。
- 对照：同 target 的 ma60；V3 权重迁移仅作参考，不当作 V3 自身 OOS。
- 不因某 target 好就换 target；不产生生产建议。

## 4. 判定

- 修正版仍是 exploratory；2026 是事后 OOS。
- 若 `u5_top30` 的 cluster9/rep9 仍无正增量：记录“修正后未观察到增量”，
  不换 ma60。
- 若出现正增量：记录“值得下一轮前瞻验证”，不直接上生产。
- `quiet5`/`abs5` 只用于口径对照；不据此选模型。

## 5. 输出

- 脚本：`scripts/audit_node2_new_y_composite_v2.py`
- JSON：`data/_replay/node2_new_y_composite_v2.json`
- 报告：`docs/got/plans/GOT_NODE2_NEW_Y_COMPOSITE_V2_REPORT_20261127.md`
- 生产零改动。
