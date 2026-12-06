# Node 2 / Node 6 研究线（2026-11-16 ~ 2026-12-02，已冻结封存）

> 原位置：`docs/got/plans/`；搬迁日 2026-12-05。
> 预注册与阈值 JSON 零字节改动；仅 5 份报告/计划因搬迁修正了相对链接，正文节号引用仍有效。
> 本目录不再更新。后续研究前提见 [`../../RESEARCH_REDLINES_AND_ASSETS.md`](../../RESEARCH_REDLINES_AND_ASSETS.md)。

| 文件 | 性质 / 结论 |
| --- | --- |
| `GOT_NODE2_9CLUSTER_ALL_SUBSETS_PREREGISTRATION_20261128.md` | 9 簇直接全子集穷举预注册（executed_exploratory） |
| `GOT_NODE2_9CLUSTER_ALL_SUBSETS_REPORT_20261128.md` | 全子集穷举：511 个 q 全 1，无子集显著 → `stop_no_subset_increment` |
| `GOT_NODE2_B_RESIDUAL_PREREGISTRATION_20261117.md` | B 残余预注册（launch 6 维 / ambush 4 维 / 低位 / FAST；独立 BH m=11） |
| `GOT_NODE2_B_RESIDUAL_REPORT_20261117.md` | B 残余探针：0/11 过闸且全部配对差为负；可测单因子/复合集全 null |
| `GOT_NODE2_CANONICAL_DEDUP_REPORT_20261129.md` | canonical 去重/聚簇 v3：89 候选压到 71 组（63 单因子 + 8 多成员）；旧「72→10」是固定 K=10 产物 |
| `GOT_NODE2_CANONICAL_DEDUP_RUN1_20261129.md` | 第 1 次运行 S0 中止记录（aborted_unregistered_mirror），生产零改动 |
| `GOT_NODE2_CANONICAL_MODEL_SCREEN_PREREGISTRATION_20261129.md` | 6 个模型族的 CV 筛选预注册；任何情况都不是确认，只标 `eligible_for_fresh_confirmation` |
| `GOT_NODE2_CANONICAL_MODEL_SCREEN_REPORT_20261129.md` | 6 族中仅 HistGBDT 的 2026 诊断为正（+2.01pp vs ma60，CI 跨 0）；线性/稀疏/子集模型 OOS 全负 |
| `GOT_NODE2_CANONICAL_RAW_UNIT_GBDT_ADDENDUM_20261129.md` | raw-unit GBDT 诊断：组压缩只在 CV 稀释 0.8pp；瓶颈仍是特征基/regime，不是组压缩 |
| `GOT_NODE2_CANONICAL_SCALE_FIX_ADDENDUM_20261129.md` | 样本权重尺度 bug 修正记录（L1/ElasticNet 全零、L2 近等权的根因） |
| `GOT_NODE2_CANONICAL_SUPERVISED_PREREGISTRATION_20261129.md` | 71 组 canonical 监督层评估预注册（executed_negative_diagnostic） |
| `GOT_NODE2_CANONICAL_SUPERVISED_REPORT_20261129.md` | 71 组 L2 logistic：CV 微过、2026 −1.06pp vs ma60；监督权重没有 OOS 增量 |
| `GOT_NODE2_CANONICAL_SUPERVISED_REPORT_V2_20261129.md` | 尺度修正后 CV 低于等权、2026 −2.96pp；旧「CV 微过」是约 n 倍过正则伪影 |
| `GOT_NODE2_CAPACITY_PREREGISTRATION_20261130.md` | 单模型容量控制预注册（K=100 主指标、90% block bootstrap、2026 diagnostic） |
| `GOT_NODE2_CAPACITY_REPORT_20261130.md` | H1 拒绝：容量有害，加深/加树 K=100 退化 −4.2..−15.7pp；depth3/200 树是正则最优点 |
| `GOT_NODE2_CHAN_STRUCTURE_FACTORS_PREREGISTRATION_20261129.md` | 缠论结构因子预注册（11 个价格结构因子；家族 B 组合规则） |
| `GOT_NODE2_CHAN_STRUCTURE_FACTORS_REPORT_20261129.md` | 单因子 0/11、预注册组合 0/3 过闸；结构信息是新的但未转化为 top30 命中 |
| `GOT_NODE2_CLASSIC_ALGOS_REPORT_20261129.md` | 21 个经典信号中 6 个高于 ma60，其中 3 个属低波/低 ATR 簇且 train IC 为负（regime 翻转） |
| `GOT_NODE2_CLUSTER6_ALL_SUBSETS_PREREGISTRATION_20261128.md` | 簇6基底 + 其它簇全子集穷举预注册（executed_exploratory） |
| `GOT_NODE2_CLUSTER6_ALL_SUBSETS_REPORT_20261128.md` | 256 子集穷举 → `stop_no_subset_increment` |
| `GOT_NODE2_CLUSTER_ALL_INDEPENDENT_PREREGISTRATION_20261128.md` | 非簇6簇独立单簇叠加预注册（executed_exploratory） |
| `GOT_NODE2_CLUSTER_ALL_REPORT_20261128.md` | 非簇6簇全试 → `stop_no_cluster_increment` |
| `GOT_NODE2_CLUSTER_DEDUP_9SCORE_PREREGISTRATION_20261128.md` | 簇内去重 9 簇分数预注册（preregistered_not_run） |
| `GOT_NODE2_CLUSTER_FORWARD_PREREGISTRATION_20261128.md` | ma60 基底 + 非簇6簇顺序前向预注册（executed_exploratory） |
| `GOT_NODE2_CLUSTER_FORWARD_REPORT_20261128.md` | 顺序前向：最低重合的簇先加即失败 → `stop_no_cluster_forward_increment` |
| `GOT_NODE2_COMBINATION_PREREGISTRATION_20261117.md` | 组合阶梯 Stage 0 预注册（52 因子 top30 并集可行性上界、5 horizon、80% 门槛） |
| `GOT_NODE2_COMBINATION_UNION_REPORT_20261117.md` | Stage 0：五 N 的 OOS 并集召回 92.7%–95.2%，但并集中位 293–294、占宇宙 82.5%–82.9%，仅可行性上界 |
| `GOT_NODE2_COMBINATION_BLOCK_EQUAL_PREREGISTRATION_20261117.md` | 6f.1 预注册（五经济块等权、51 因子、25 臂 BH、OOS 召回闸门） |
| `GOT_NODE2_COMBINATION_BLOCK_EQUAL_REPORT_20261117.md` | 6f.1：Node 2 召回 0/25 过闸，stop；不启动 6f.2 |
| `GOT_NODE2_COMBINATION_PREREGISTRATION_20261130.md` | 组合与信息增量预注册（base77；4 变体 BH + 90% block bootstrap） |
| `GOT_NODE2_COMBINATION_REPORT_20261130.md` | 无变体过 BH，base77 保留；`reg_d2_150_decay` 最强但 CI 下界为负 |
| `GOT_NODE2_COMPOSITE_AUDIT_20261127.md` | 复合因子审计：ma60 公式无误；同分数不同 Y 的 precision/recall 变化来自标签集合，不是公式 bug |
| `GOT_NODE2_DECAY_VALIDATION_PREREGISTRATION_20261130.md` | 时间衰减独立验证预注册（按季度扩窗重训、严格 embargo、OOS 不变） |
| `GOT_NODE2_DECAY_VALIDATION_REPORT_20261130.md` | `base77_decay` / `reg_d2_150_decay` 在 K=100/150 均负；时间衰减未获独立验证 |
| `GOT_NODE2_DEDUP_EVENT_PREREGISTRATION_20261130.md` | 去重 77 单元 + 事件因子表示消融预注册（base80；H1/H2/H3） |
| `GOT_NODE2_DEDUP_EVENT_REPORT_20261130.md` | H1 成立（80→77 是清洁简化）；H2/H3 拒绝（事件因子表示本身为负） |
| `GOT_NODE2_FACTOR_AUDIT_20261116.md` | Node 2 四维强度因子审计：权重从未标定；5/10/20 日方向为负 → v2 cutover 闸门未过 |
| `GOT_NODE2_FACTOR_CALIBRATION_20261116.md` | Phase 1 三实验：beta 证伪、权重臂全未过闸、launch 降级观察 |
| `GOT_NODE2_FACTOR_CEILING_PREREGISTRATION_20261117.md` | 五族 41 因子天花板预注册（A 宽度/B Node2 已算层/C 经典价量/D 库函数/E 截面结构；quiet8 + BH-FDR） |
| `GOT_NODE2_FACTOR_CEILING_REPORT_20261117.md` | 41 因子天花板：0/41 过闸；最好 `c_ma60_bias` 25.3%（q=0.277）；宽度动态族 null |
| `GOT_NODE2_FACTOR_CLUSTER_STATUS_20261129.md` | 因子聚簇与代表因子研究现状：`node2_recall_gate_defined`；当前判定 `decay_wf_rejected` |
| `GOT_NODE2_FACTOR_DEDUP_CLUSTER_METHOD_20261129.md` | 因子去重与聚簇 v3 冻结规格（method_frozen_not_run，未执行聚类、未读 OOS） |
| `GOT_NODE2_FACTOR_HORIZON_PREREGISTRATION_20261117.md` | factor×horizon 预注册（52 因子×5 horizon；θ_N=8%×√(N/5)；260 假设联合 BH） |
| `GOT_NODE2_FACTOR_HORIZON_REPORT_20261117.md` | 0/260 三条件过闸；慢趋势只抬召回不抬选中集 alpha；`c_ma60_bias` 后续转正为短名单主键 |
| `GOT_NODE2_FULL_SAMPLE_COMPOSITE_PREREGISTRATION_20261127.md` | 全样本复合/聚簇基准预注册（198,228 行 × 47 因子；555 有效 Y 日） |
| `GOT_NODE2_FULL_SAMPLE_COMPOSITE_REPORT_20261127.md` | V3 logit 全样本 precision 10.55%、2026 段 11.89%，显著差于 ma60；保留簇/rep 等权同样更差 |
| `GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_PREREGISTRATION_20261127.md` | 全样本因子面板预注册（Y_high = 每日 U5 top30；不重跑 T） |
| `GOT_NODE2_FULL_SAMPLE_FACTOR_PANEL_REPORT_20261127.md` | 不换因子：`c_mom10` 全样本 +0.91pp、CI [−0.55,+2.30]、q=0.67；2026 段 −0.62pp |
| `GOT_NODE2_GAP_FILTER_PREREGISTRATION_20261130.md` | Gap Filter 预注册（训练剔除中间带能否提高 top30 召回） |
| `GOT_NODE2_GAP_FILTER_REPORT_20261130.md` | H1/H2 拒绝：剔除中间带 K=100 −4.6pp、K=150 −3.7pp、τ=0.5 −4.9pp |
| `GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_PREREGISTRATION_20261127.md` | ma60 锚定 + 单因子 λ 扫描预注册（executed_exploratory） |
| `GOT_NODE2_MA60_ANCHORED_SINGLE_FACTOR_REPORT_20261127.md` | `c_ma10_bias` OOS 更高但 q=0.3172 未过闸；`b_vol20` 有风险代理属性且 CI 跨 0；需 fresh 数据确认 |
| `GOT_NODE2_MA60_CMA20_STACK_PREREGISTRATION_20261127.md` | ma60 + c_ma20 锚定 + 其它簇单因子 λ 预注册（executed_exploratory） |
| `GOT_NODE2_MA60_CMA20_STACK_REPORT_20261127.md` | 无证据支持继续叠加其它簇因子 → `stop_no_other_cluster_increment` |
| `GOT_NODE2_MA60_RANKING_PROMOTION_20261118.md` | 转正报告：`c_ma60_bias` 单因子主键、缺失回退、`GOT_NODE2_MA60_RANKING=0` 回滚；Node 2-only 闸过但绝对 80% 未达 |
| `GOT_NODE2_MISSING_MF_PREREGISTRATION_20261130.md` | 缺失值/列采样/迭代数消融预注册（H1–H4） |
| `GOT_NODE2_MISSING_MF_REPORT_20261130.md` | H1–H3 拒绝（均未达 1pp 主门槛）；H4 弱成立（200 树无明显过拟合） |
| `GOT_NODE2_MODEL_PROBE_PREREGISTRATION_20261117.md` | 监督模型探针预注册（52 因子；logistic + HGB 16 组；BH m=2） |
| `GOT_NODE2_MODEL_PROBE_REPORT_20261117.md` | 0/2 过闸；HGB 呈过拟合方向；logistic OOS 名义正但 CV/IC 不支持；不产生排序键 |
| `GOT_NODE2_NEW_Y_COMPOSITE_PREREGISTRATION_20261127.md` | 新 Y 复合预注册（exploratory；不搜索新因子、不调簇数/S/T） |
| `GOT_NODE2_NEW_Y_COMPOSITE_REPORT_20261127.md` | `newY_cluster9` OOS 14.52%（−2.16pp vs ma60）、`newY_rep9` 12.68%（−4.00pp）；无正增量 |
| `GOT_NODE2_NEW_Y_COMPOSITE_V2_PREREGISTRATION_20261127.md` | 新 Y 复合 CV/Y 口径修正预注册（exploratory） |
| `GOT_NODE2_NEW_Y_COMPOSITE_V2_REPORT_20261127.md` | CV purge 修正后仍无正增量；ma60 仍是 incumbent，但按高召回验收不合格 |
| `GOT_NODE2_PHASE5_PREREGISTRATION_20261116.md` | Phase 5 预注册（扩史窗口/臂清单/block bootstrap + BH-FDR，运行前冻结） |
| `GOT_NODE2_PHASE5_REPORT_20261116.md` | Phase 5 扩史复核（574 日）：57 日结论未在 OOS 复现；无臂过闸，Phase 3 不触发 |
| `GOT_NODE2_PHASE6C_PREREGISTRATION_20261116.md` | Phase 6c 预注册（population 召回主指标/容量/事件排除代理/80% 验收） |
| `GOT_NODE2_PHASE6C_RECALL_REPORT_20261116.md` | Phase 6c 召回探针：quiet8 15.8% vs 80%；raw 23.5%；top5 18.3%；现行短名单不合格 |
| `GOT_NODE2_POSITIVE_EXPERT_PREREGISTRATION_20261130.md` | 正样本聚簇专家 A/B 预注册（须同时胜 base77 与同权重随机分组专家） |
| `GOT_NODE2_POSITIVE_EXPERT_REPORT_20261130.md` | 路线失败关闭：聚簇专家低于 base77，也低于同规模随机分组专家；问题在边界划分 |
| `GOT_NODE2_RECALL_GATE_ADDENDUM_20261129.md` | 二分召回门控诊断：16.7% 是 Node 6 top30 指标；Node 2 K=100 50.1%、K=150 65.2%，GBDT 相对 ma60 +13–15pp |
| `GOT_NODE2_SHRINKAGE_PREREGISTRATION_20261130.md` | 反向容量网格预注册（base77；8 变体 BH q=0.10） |
| `GOT_NODE2_SHRINKAGE_REPORT_20261130.md` | 无变体过预注册门槛，base77 保留；`d2_150` 点估计最高但 CI 跨 0 |
| `GOT_NODE2_STRATEGY_FACTORS_BATCH2_PREREGISTRATION_20261129.md` | 策略 skill 因子批 2 预注册（家族 C/D 各自 BH q<0.05） |
| `GOT_NODE2_STRATEGY_FACTORS_BATCH2_REPORT_20261129.md` | 单因子 0/6、预注册组合 0/3 过闸；最好者只是既有反转因子的精确排名镜像 |
| `GOT_NODE2_TECHNICAL_FACTOR_GAP_AUDIT_20261128.md` | 技术因子缺口审计：有遗漏，当前 47 因子在结构/经典算法等方向覆盖不足 |
| `GOT_NODE2_TECH_CLUSTER_SUBSETS_PREREGISTRATION_20261128.md` | 经典技术因子聚簇 + 代表因子全子集预注册；`quiet8`/`raw ret5` 口径已于 11-29 退役 |
| `GOT_NODE2_TECH_CLUSTER_SUBSETS_REPORT_20261128.md` | 255 个子集 OOS Δ 全部为负 → `stop_no_tech_cluster_increment` |
| `GOT_NODE2_TECH_CLUSTER_YHIGH_REEVAL_PREREGISTRATION_20261128.md` | 技术簇代表因子按冻结 Y_high 复核预注册（preregistered_not_run） |
| `GOT_NODE2_TRAINED_WEIGHT_UNION_PREREGISTRATION_20261128.md` | 训练期学权重 + union 候选 + K30 预注册（executed_exploratory） |
| `GOT_NODE2_TRAINED_WEIGHT_UNION_REPORT_20261128.md` | 模型 vs 等权 +0.452pp、CI [−2.45,+3.37] 不显著 → `stop_no_trained_weight_increment` |
| `GOT_NODE2_UNIFIED72_CLUSTER_PREREGISTRATION_20261129.md` | 47+25 全量重聚簇代表因子全子集预注册（executed_exploratory） |
| `GOT_NODE2_UNIFIED72_CLUSTER_REPORT_20261129.md` | 统一重聚簇没有产生超过 ma60 的代表组合 → `stop_no_unified72_increment` |
| `GOT_NODE2_UTILITY_REGRESSION_PREREGISTRATION_20261130.md` | 截断效用回归预注册（`reg_fill05` 主比较；4 变体 BH） |
| `GOT_NODE2_UTILITY_REGRESSION_REPORT_20261130.md` | 主假设未过门槛，base77 保留；`reg_fill05` 点估计 +0.82pp 但 CI 跨 0、q 未过 |
| `GOT_NODE2_WEIGHTED_COMPOSITE_PREREGISTRATION_20261126.md` | 加权多因子复合预注册（52 因子剔 5 个 `e_family_*`、聚类代表、非负 logistic、5 折 + 牛/熊 holdout） |
| `GOT_NODE2_WEIGHTED_COMPOSITE_REPORT_20261126.md` | stop @ §8.1：因子集跨折 Jaccard 中位数 0.500 < 0.60；未拟合最终模型、未读 holdout |
| `GOT_NODE2_WEIGHTED_COMPOSITE_V2_PREREGISTRATION_20261126.md` | 加权复合 V2 预注册（全局一次因子确认 + N=5 连续收益 rank IC + dev 内块 bootstrap） |
| `GOT_NODE2_WEIGHTED_COMPOSITE_V2_REPORT_20261126.md` | stop @ 簇代表率：content Jaccard 0.8409 通过，但 launch/accel 簇 7 仅 10/20 |
| `GOT_NODE2_WEIGHTED_COMPOSITE_V3_PREREGISTRATION_20261126.md` | 加权复合 V3 预注册（合并 V2 簇 6+7 冻结 30 成员、9 簇、固定分区代表率闸 ≥16/20） |
| `GOT_NODE2_WEIGHTED_COMPOSITE_V3_REPORT_20261126.md` | 稳定性通过（4 簇均 20/20），但 holdout quiet8 15.72% vs baseline 28.31%、bull −25.05pp → stop；复合线关闭 |
| `GOT_NODE2_YS_TARGET_VALIDATION_20261127.md` | Y（高收益目标）/S（稳健）/T（可执行）定义与验证；不训练/不调因子 X，不切生产 |
| `GOT_NODE6_FUSION_IMPL_20261124.md` | 融合评分实施计划（Batch 1/2 已实施；A6 只做跨 node 比对/语义提取，`a6_strength` 不入主模型） |
| `GOT_NODE6_FUSION_REPORT_20261125.md` | F0 pilot 未过闸（RankIC −0.111、PBO 0.729）；维持 v2，不启动 F1、不切生产 |
| `GOT_NODE6_GATE_ABLATION_PREREGISTRATION_20261118.md` | Node 6 闸门消融预注册（17 项清单/压制-保留配对差/日期簇 CI/可测性边界） |
| `GOT_NODE6_GATE_ABLATION_REPORT_20261118.md` | v1 桶时代读数：0 个达退役线；主线截断 protective；过热/G4 null；G1 inert；保留集绝对 −0.49pp |
| `GOT_NODE6_V3_BACKTEST_REPORT_20261118.md` | v3 Phase 3 回测：N 全网格 CI 跨 0、否决集全部 insufficient_power、A6 覆盖率 42.1% → 不冻结参数、不切生产 |
| `GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md` | 直接切换实施计划（2026-11-23，已执行 → hold）：v2 不作基准、删除 Phase 4 影子、A1–A8 契约修复 |
| `GOT_NODE6_V3_DIRECT_SWITCH_PREREGISTRATION_20261123.md` | 直接切换预注册（冻结协议；B0=K30、主臂 G/兜底 R、N 冻结规则、阈值、停止规则、回滚） |
| `GOT_NODE6_V3_DIRECT_SWITCH_REPORT_20261123.md` | 直接切换执行报告：`hold`；A6 36 日回放（35 ok+1 `S1_empty`）、G h5 −0.16pp、胜率 48.4%、R tie 98.1% → 保持 v2 |
| `GOT_NODE6_V3_DIRECT_SWITCH_THRESHOLDS_20261123.json` | 机读阈值，被 `evaluate_node6_v3_direct_switch.py` 读取 |
| `GOT_NODE6_V3_PLAN_20261118.md` | Node 6 v3 整体变革计划（短名单孔径 K=30 / Node 4 AI 归属 / R-G-H 互斥 / 仓位公式替换）；Phase 0–3 已实施，Phase 3 未过闸 |
| `GOT_NODE6_V3_PREREGISTRATION_20261118.md` | v3 预注册（逐层 OOS、MDE≈0.50σ_d、否决/A6/N 判定式、BH 家族、停止规则） |
| `GOT_NODE6_V4_RECALL_PREREGISTRATION_20261201.md` | 召回驱动 v4 A 段预注册（第一轮：LLM 归属 ∪ T2 资金绝对额 ∪ 埋伏池 → invalid_data 否决 → fold60） |
| `GOT_NODE6_V4_RECALL_REPORT_20261201.md` | A 段门禁 FAIL：日均 `Recall@Cap60` 9.52% vs 50%；最宽松补全仍 37.0% → 不执行 B/C，生产仍 v2 |
| `GOT_NODE6_V4_RECALL_PREREGISTRATION_20261202.md` | v4 第二轮预注册（删埋伏路、T2 改自身时序 Z-Score、新增 ma60 过热否决） |
| `GOT_NODE6_V4_RECALL_REPORT_20261202.md` | 第二轮 H1 仍 FAIL 9.19%（H2 PASS 0.43pp）→ 不执行 B/C，生产仍 v2 |
