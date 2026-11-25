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
> 都是更新前的 GOT 产物，覆盖率为 0。**2026-11-25 用户已停止 LLM 供给，v3 前不再跑
> v2 GOT**，因此不能靠再跑一次 `python main.py --got` 回填历史；历史新字段也无法
> 无前视反演（Node 3 取的是当日实时数据）。本轮 C 组读数只代表 legacy 资金轴。
>
> 用 `data/_review/node3_*_2026112{4,5}.json` 的真实新快照对 11-18 K30 做**名称映射
> 冒烟**（不参与面板/收益）：`sector_flow_metrics` 30 板命中 **7**，`position.boards`
> 命中 **3**；剩余 TDX 行业板在东财概念/行业流里没有同名数据。新版 Node 3 能提高
> 字段丰富度，但**不会自动解决 K30 资金覆盖率**；需另立数据源/映射工作，不能放宽
> 匹配级联或改写历史归档。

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

**执行约束（2026-11-25）：LLM 供给已停；v3 做好前不再跑 v2 GOT。**
因此不把“重跑完整 GOT”作为下一步，也不再消耗 token 去补历史 LLM 产物。

下一步按优先级：

1. **历史口径不再追补**：66 日面板保持 legacy C 轴；F0 的 −0.111 只作
   “legacy 资金轴 + 现有 A6 子样本”的 pilot，不冒充新版 Node 3 结论。
   不重放 Node 3 到历史日期（实时接口会引入前视）。
2. **零 LLM 的 forward-only 数据流**（另立 WI）：只对“当日”抓取
   `sector_flow_metrics/market_flow/position`，落 forward 快照，不回写历史；
   等未来有足够带标签的 forward 日，再做新版 C 轴的独立预注册。
3. **v3 离线工作继续用现有归档**：Node 2/4/5/A6 已有 36 日产物；不再为
   补 A6 调 LLM。若必须扩 A6，等 LLM 供给恢复且另行批准预算。
4. **覆盖率是结构问题**：真实新 Node 3 快照对 K30 的 flow 命中仅 7/30、
   position 3/30；要先解决 TDX→东财资金板块映射/数据源，而不是调 F0 权重。
5. F1 门槛维持 ≥120 node 日、≥60 A6 日；当前 66/36 不达标，且无新 token
   计划 → **F1 继续 stop**。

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
