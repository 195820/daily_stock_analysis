# GOT Node 2 新 Y 复合 — 预注册

- 日期：2026-11-27
- 状态：offline only；**不切生产、不改 `_pre_rank_features`、不写 DB/归档**
- 上游：
  - `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md`（Y_high = 每日 U5 top30）
  - `GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md`（V3 冻结复合/簇基准；V3 已 STOP）
- 用户前提：**聚簇结构可以复用；前版 Y 的因子读数/代表/权重不能复用**。本预注册只复用 V3 的 **9 簇成员表**，不复用 V3 reps、weights、IC、λ、holdout 结果。

## 1. 目标

用新 Y（每日 U5 top30）重新做多因子加权复合：

1. 以 V3 的 9 个簇为**固定分组**；
2. 在新 Y 的 **train** 上重新选代表、重新拟合权重；
3. 在 **OOS 2026** 上评估；
4. 与 `ma60`、旧 V3 冻结复合对照，block CI + BH-FDR；
5. 不搜索新因子、不翻符号、不调 S/T。

## 2. 数据与切分（冻结）

- `node2_single_ranking_dataset.npz`：198,228 行 × 47 因子；数据 561 日。
- 有效 Y **555 日**（2024-07-17~2026-11-02）：
  - 2024-07-16 `_vol20` warmup → U5 全 NaN；
  - 2026-11-03~11-09 无 T+5 → U5 全 NaN。
- `x`：direction-adjusted midrank，缺失 0.5；不翻符号。
- **Train**：2024-07-17~2025-12-31（356 日）。
- **OOS**：2026-01-01~2026-11-02（199 日）。
- **重要**：2026 已被前序研究看过；本 OOS 是**事后 OOS**，不是新鲜独立样本。所有选择（代表、λ）只用 train；但结论仍需标注 exploratory。

## 3. 特征（只用簇结构，不用旧 Y 结果）

### 3.1 Primary：9 簇均值

- 复用 `node2_weighted_composite_v3.json` 的 `final.cluster_members`（9 簇，47 因子）。
- 每簇分数 = 簇内成员 `x` 的等权均值；得到 9 维特征 `Z_cluster`。
- 不选代表、不读旧 IC、不读旧权重；所有 47 因子都只通过簇均值进入。

### 3.2 Secondary：9 个新 Y 代表

- 每簇在 **train 356 日**内选一个代表：
  - 对簇内每个因子，计算逐日截面 Spearman(`x_f`, `U5`)；
  - 取 train 日均 rank IC 最高者；tie 按 key 字典序；
  - **不看 2026、不看旧 Y 的 rep/IC**。
- 得到 9 维 `Z_rep`；拟合流程与 Primary 完全一致。
- Primary/Secondary 都报，不按 OOS 结果择优；不重新选簇。

## 4. 标签与模型（冻结）

- 标签：`Y=1` 若该板块在该日 U5 top30；否则 0（每日 30 正例）。
- 模型：非负 logistic，L2 只罚权重，截距自由；`fit_weighted_logistic`（复用 V3 实现）。
- 样本权重：全局类别平衡（正例总权重 0.5，负例总权重 0.5）。
- λ 网格：`0.01, 0.1, 1.0, 10.0`。
- **train-only 时间序列 CV**（4 折 expanding）：
  - 训练截止 40%/55%/70%/85% train 日；验证为紧随其后的 15% train 日（最后一折到 train 末尾）；
  - 每折只用训练日拟合，验证日只算 precision@30；
  - 取 4 折平均 validation precision@30 最高的 λ；tie 取更小 λ。
- 最终用全部 356 train 日拟合；OOS 不参与任何选择。
- 分数 = logit；每日按分数取 top30；不调 K、不加 N、不做阈值。

## 5. 评估与不确定性

- 主指标：OOS precision@30（Y_high top30）、recall、rankIC、top30 净超额；Y&S（`up_day_ratio>=0.8`）净超额/OOS/maxDD。
- 分段：train / OOS / full（描述）；年/半年/regime 附表。
- 对照：`ma60`、旧 `v3_logit`、旧 `cluster_equal_retained`、`c_mom10`。
- 对每个新复合 − `ma60` 的逐日 precision 差做 moving-block bootstrap（block_len=5、2000 次、seed 42）；full 与 OOS 分别做。
- 主要家族：`newY_cluster9`、`newY_rep9` vs `ma60`；BH-FDR 2 个 q（full 与 OOS 分开）。
- 负向差值用 `p_lt0`/CI 下界读；不能用 `p_gt0` 读成“无差异”。
- 不因某分割好就改 λ/代表/簇；不产生生产建议。

## 6. 判定

- 本预注册是 exploratory；OOS 事后，不构成“可直接上线”的证据。
- 若新 Y 复合的 OOS CI 下界 >0 且 q<0.10：记录为“值得下一轮前瞻验证”；仍需新数据/新预注册，不直接切生产。
- 若 CI 跨 0：记录“未观察到稳定增量”，不换 ma60。
- 若 CI 全 <0：记录“新 Y 复合更差”，关闭该复合。
- 不搜索新因子、不调簇数、不调 S/T；生产零改动。

## 7. 输出

- 脚本：`scripts/audit_node2_new_y_composite.py`
- JSON：`data/_replay/node2_new_y_composite.json`
- 报告：`docs/got/plans/GOT_NODE2_NEW_Y_COMPOSITE_REPORT_20261127.md`
- 终端：λ CV、9 簇代表、train/OOS/full 表、CI/q、旧 V3 对照
- 复现：

```bash
python scripts/audit_node2_new_y_composite.py \
  --json data/_replay/node2_new_y_composite.json
```

## 8. 运行后约束

- 只回填读数，不改 §3-§5 定义。
- 若实现 bug：先记录、修脚本、重跑，报告注明。
- `git status` 只应有研究脚本/报告/JSON；生产代码零改动。
