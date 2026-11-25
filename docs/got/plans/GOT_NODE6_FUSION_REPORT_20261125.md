# GOT Node 6 融合评分 F0 pilot 报告（2026-11-25）

> 性质：**pilot**，不是切换判定。未改 `GOT_NODE6_CORE`（保持 v2），未新增影子，
> 未回调 2026-11-23 的阈值/N/veto。F0 是零训练等权 rank 复合，结论只回答
> “是否值得继续投入 F1”。

## 1. 本轮实施范围

- Batch 1：`src/got/node6/fusion_features.py`、`fusion_labels.py`、
  `scripts/build_node6_fusion_dataset.py`；A6 只提取 relations/families/confidence，
  `a6_strength` 只落 `a6_strength_diag`，不进主特征。
- Batch 2：`src/got/node6/fusion.py`（F0 模型卡/rank/覆盖率收缩）、
  `scripts/evaluate_node6_fusion.py`（RankIC/top-N/消融/简化 DSR·PBO）。
- Node 3 2026-11-25 新字段已接线：`sector_flow_metrics.flow_ratio/divergence`、
  `market_flow`、`position.boards.exclusive/overlapping`（杠杆/机构/游资）；
  旧归档缺字段自动降级，不伪造 `flow_ratio`。
- 生产推理尚未接线（按计划 Batch 6 只在 switch 后做）；本轮只读归档。

## 2. 面板

| 指标 | 读数 |
|---|---|
| 有效交易日 | **66**（69 个 sector 目录：2 个 backup/pre_fix + 1 个 empty_aperture 剔除） |
| 板块-日行 | **1,816** |
| A6 日 | **36** |
| AI 归属日 | **5** |
| h5 标签覆盖 | **90.91%** |
| h10 标签覆盖 | **84.31%** |
| 平均孔径 | 27.5 |

关键特征覆盖：

| 组 | 覆盖 |
|---|---:|
| T ma60 / 5d动量 / 10d动量 / 20d回撤 | 94.2% / 97.5% / 97.5% / 97.5% |
| T relative_strength / breadth / overheat | 100% / 94.8% / 88.6% |
| C flow_ratio / flow_net / flow_3d / flow_5d | **0% / 30.1% / 25.8% / 16.6%** |
| C divergence / mainline / position | **29.9% / 6.1% / 0%** |
| N catalyst | 76.6% |
| S sentiment | 100% |
| A a6_rel_count / a6_confidence | 57.8% / 24.3% |

> ⚠️ Node 3 新字段（flow_ratio / market_flow / position）已实现消费，但当前归档
> 都是更新前的 GOT 产物，覆盖率为 0；需要下一次完整 `python main.py --got` 才会落新字段。
> 本轮 C 组读数主要来自旧 `sector_flow_all/3d/5d`，不能代表新版 Node 3 上限。

## 3. F0 结果（h5，超额基准 = K30 等权）

| 变体 | RankIC | IC 95% CI | top5 超额 | top5 95% CI | 胜率 | IC 天数 |
|---|---:|---:|---:|---:|---:|---:|
| **full** | **−0.1112** | [−0.2688, +0.0311] | **−0.4065%** | [−0.8982%, +0.0195%] | 44.64% | 56 |
| no_a6 | −0.1490 | [−0.3043, −0.0051] | −0.3810% | — | 43.33% | 60 |
| no_c | −0.1512 | [−0.3040, −0.0114] | −0.5374% | — | 43.33% | 60 |
| no_n | −0.1377 | [−0.2921, +0.0068] | −0.3760% | — | 41.67% | 60 |
| no_s | −0.0299 | [−0.1319, +0.0791] | −0.2059% | — | 54.55% | 44 |
| no_t | +0.0040 | [−0.0877, +0.1013] | −0.2073% | — | 43.18% | 44 |

其他读数：

- full `mean_long_short = −0.80%`，top5 换手 67.5%，平均覆盖率 66.2%；
- A6 增量：top5 **−0.125pp** CI [−0.360pp, +0.059pp]；RankIC **+0.0091** CI
  [−0.0043, +0.0233]；A6 组平均覆盖 24.65%（36/66 日）；
- PBO（6 变体、8 块 CSCV）**0.7286**；DSR（近似，6 trials）**0.0**；
- pilot gate：`n_days_top>=20` 通过，`RankIC>0` / `top5>0` **未通过** → `pass=false`，
  `switch_allowed=false`。

## 4. 解释

1. **T 组在本样本内是反向的**：`t_relative_strength` 平均 IC −0.159、
   `t_ma60_bias` −0.117、`t_momentum_10d` −0.148、`t_turnover_expansion` −0.123；
   `no_t` 变体 IC 回到约 0。短名单本身按 `ma60_bias` 截断 K30，池内再按趋势正向
   加权可能变成“追高”，与 6 个月样本的均值回归一致。
2. **C 组方向更符合预期但样本稀薄**：`c_flow_5d` IC +0.201（n=36）、
   `c_flow_net` +0.138（n=48）、`c_mainline_consistency` +0.328（n=13）、
   `c_flow_divergence` +0.097（n=47）；旧归档覆盖不足，且 n 小，不能据此冻结。
3. **A6 增量不成立**：relations 的 `max_strength/conf_mean` 方向为正（+0.17/+0.21，
   n=19），但 `dir_consistency` 为 −0.234，组内互相抵消；A6 组覆盖仅 24.6%，
   top5 增量点估计为负。`a6_strength` 未进主模型，避免二次汇聚。
4. **不能看结果翻符号**：本轮不把 T 改成反向、不因 C 的 +IC 单独提权；那会把
   pilot 变成事后拟合。若下一轮要做“选择后残差/方向校正”，必须新预注册。

## 5. 结论与下一步

**结论：F0 pilot 未通过，维持 v2，不启动 F1，不切生产，不加影子。**

下一步按优先级：

1. 跑一次完整 `python main.py --got`（或在有网环境跑 Node 3），让
   `sector_flow_metrics` / `market_flow` / `position` 落归档；重建面板后先看
   C 组覆盖是否从 0/30% 提升，而不是先看收益。
2. 若新 Node 3 数据到位，重新冻结一份**新**预注册（可包含
   “短名单选择后的 T 方向/残差”假设），再跑 F0；本轮读数只作探索，不作确认。
3. A6 仅 36 日；若要检验 A6 增量，先补剩余 33 日（同 prompt/model），
   且把 A6 从“单组等权”改成“relations/confidence 子组”另立预注册。
4. F1 门槛维持 ≥120 node 日、≥60 A6 日；当前 66/36 不达标。

## 6. 产物与验证

| 产物 | 路径 |
|---|---|
| 面板 | `data/_replay/node6_fusion/panel.jsonl` |
| 面板元信息 | `data/_replay/node6_fusion/panel_meta.json` |
| F0 模型卡 | `data/_replay/node6_fusion/fusion_v0.json` |
| F0 审计 | `data/_replay/node6_fusion/f0_audit.json` |
| 代码 | `src/got/node6/fusion{,_features,_labels}.py`、`scripts/{build_node6_fusion_dataset,train_node6_fusion,evaluate_node6_fusion}.py` |
| 测试 | `tests/test_node6_fusion{,_features,_labels}.py` |

验证：新增 **14 passed**；与 Node 6 既有回归合计 **48 passed**
（`test_node6_v3_core` / `test_node6_feature_consumption` 未回归）。
