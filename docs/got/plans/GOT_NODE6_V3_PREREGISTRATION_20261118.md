# Node 6 v3 预注册：短名单孔径 + 证据评分 + 回测定参（2026-11-18）

> 性质：**先冻结、后运行**的预注册执行件（计划 §3 Phase 0 第 1 条 / §6 Phase 3 口径）。
> 上游：`GOT_NODE6_V3_PLAN_20261118.md`（审核后修订 v2）；锚点 `f784707`
> （Node 2 `ma60_bias` 短名单主键转正）+ 工作区 Phase 3 闸门消融清理。
> 本文冻结后，正式回测不得改口径；只能追加「运行后更正追记」并保留原判据。

## 0. 签字状态（冻结时点，2026-11-18）

计划 §9 的第 2、3 项要求「Phase 0 预注册冻结前签字」。本次实施启动时**未取得签字**，
按计划 §9「未签字按默认列执行」冻结如下：

| # | 事项 | 签字状态 | 本次执行口径 |
|---:|---|---|---|
| 1 | G1 ★★★利空否决权 | 未签字 | **保留否决权**（默认）；若后续签字移出，只降为告警 |
| 2 | null/inert 闸门处置政策 | 未签字 | **保留**（消融预注册口径）；**不得**按 v3 提议“移出决策路径” |
| 3 | 埋伏独立漏斗删除 | 未签字 | **保留**（结构性政策决策需单独签字）；不得删除选择职能 |
| 4 | A6 形态（证据不足时） | 待 Phase 3 结果 | R（raw-only）；G 仅在覆盖率 ≥60% 且不劣于 R 时采用；H 默认不启动 |
| 5 | N（证据不足时） | 待 Phase 3 结果 | 取 CI 下界 >0 的最小 N；无可行 N 不强选 |
| 6 | Node 4 模型/预算 | 待 Phase 1 | 粗归属便宜模型 + 细审主模型；≤13 次/日 |
| 7 | `selected` 预算映射 | 待签字（需量化） | `unknown` 0.55；不默认主线 1.0 |
| 8 | screener `sector_score` | 已按默认 | 保留 `strength_score` 事实字段；替换另立预注册 |

**纪律**：未签字项一律按「默认（保留）」执行；数据结论不得替代政策签字。
若 Phase 3 得出 `null/inert/insufficient_power`，报告只能写“数据不处置”，
删除类动作停在签字闸门外。

## 1. 冻结契约（v3 机制参数）

实现骨架：`src/got/node6/policy.py::Node6V3Policy`。三参数（否决集/A6 形态/N）
在回测冻结前保持「未定」：`veto_set=()`、`scoring_mode="R"`、`select_n=None`。

| 项 | 冻结值 | 说明 |
|---|---|---|
| 孔径 K | 30 | `_pre_rank_features` 短名单（`ma60_bias` 主键，`GOT_NODE2_MA60_RANKING=0` 回退旧融合） |
| 候选超集 | 短名单 ∪ 持仓 | 持仓只做 hold/reduce 标注，不参与新买；硬上限 = K + 持仓数 |
| 禁止 | `features` 全量按 `lane_hint` 选板块 | `lane_hint` 只作角色/风险标签 |
| 评分 | 证据项等权平均，缺失 = 0.5、固定分母 | `strength` 不进评分；`ma60_bias` 只排序、不二次计分 |
| A6 | R / G / H 互斥 | R=raw-only；G=glue strength；H=R+train 窗残差（默认不启动） |
| 身份 | canonical ID = Node 2 `SectorDetail.code` | 级联：A6 relations 1.0 > exact 0.95 > alias 0.85 > resolver 0.75；substring 0.4 仅诊断 |
| 评分项准入 | `match_confidence ≥ 0.75` | 低于阈值的证据项整项置 0.5 |
| 家族上限 | 每家族 ≤2 | 回测/生产可配置 |
| 仓位 | v3 公式（Phase 2 接线 Node 1 `position_limit`） | 删除 `actionable_count` / `avg_confidence` 两项；不乘 Node 6 dwell |
| Node 4 归属 | 聚簇 → 粗归属 → 合并 → 细审 | 单簇归属上限 6；细审 10 板/批；≤13 次 LLM/日 |

## 2. 数据边界（实测，2026-11-18）

| 数据 | 覆盖 | 读数 | 用途 |
|---|---|---|---|
| `board_ohlcv_cache` | 2024-06-18 ~ 2026-11-09 | **358 板 × 581 日** | 价格层 N/否决回测 |
| 归档日 | `data/got_daily/` | **70 个日期目录 / 69 个 `unified.json`** | 证据层 |
| 可分析 v2 语义日 | `confirmed_sectors[].classification` 存在 | **51 日**（v1 桶时代 50 + v2 lane 1） | Node 3/4/5 证据层 |
| `node4_raw_news` | 2026-08-24 ~ 2026-11-16 | **42 日 / 16,607 行** | Phase 1 AI 归属唯一原料 |
| `agent_glue` | 有 `agent_glue.json` 的归档日 | **35 日** | A6 对照（G/H 臂） |
| 两者交集 | raw_news ∩ glue | **32 日** | A6 vs R 对比上限 |
| `board_news_evidence` 归档 | — | **0 日** | 必须重跑 LLM，禁止假装已有 |

**已知不可用**：
- 20261116 归档由 `348d51e` 产出，早于 v2 候选接线 `92d77d3`，**不代表当前 Node 6**，
  仅作 B1 保真度对账（n=1），不作分布证据。
- 归档无 Node 3/4/5 point-in-time 重放件；证据层使用归档原值（`archive_approximation`），
  与闸门消融报告同口径。

## 3. 逐层 OOS 切分（H1）

| 层 | train | OOS | 说明 |
|---|---|---|---|
| **价格层** | `2026-08-03 ~ 2026-11-09`（缓存内 **65 日**；T+5 标签可用约 60 日，T+10 更少） | `2024-06-18 ~ 2026-07-31`（**516 日**） | 沿用 Phase 6c 逆时间切分；时间更早的一段按先例视作 OOS；不依赖 A6 的 N/否决臂 |
| **证据层（A6）** | 32 日交集全部作 train/描述 | **无时间 OOS** | 32 日不足以切出 65 日 train；只做描述性 block CI；OOS 由 Phase 4 生产影子承担 |
| **证据层（Node3/4/5 无 A6）** | 51 日归档全部作 train/描述 | 无时间 OOS | 与 Phase 3 消融同口径 |
| **生产影子** | — | ≥10 个新 v2 交易日 | 证据层唯一真正 OOS；v3 vs v2 唯一可信配对 |

**Embargo（H 残差臂）**：train 最后一日 + T+5 标签退出日必须严格早于 OOS 首日（价格层）；
证据层 H 残差只在 32 日内做 leave-one-block-out，不做跨层外推。

**功效下限**：
- 32 日、块长 5 → `block_bootstrap_stats` 计 `n_blocks=7`、`effective_days≈6.4`。
- 80% power、双侧 α=0.05：`MDE ≈ 2.80 × σ_d/√32 ≈ 0.50 σ_d`。
- 以日度前向超额横截面 `σ_d≈4pp` 估计，**MDE≈2.0pp**；实际 σ 更高时按 `0.50σ_d` 同式换算。
- 判定前先报告 `n_days/n_blocks/effective_days`；若 `effective_days<6` 或事件数<10，
  结论强制写 `insufficient_power`，不写方向性结论。

## 4. 标签与前向收益（冻结）

- 信号日 `t`：GOT 收盘后运行；**入场 = T+1 开盘**，出场 = `t+h` 收盘（`h∈{5,10,20}`）。
- 价格口径：`board_ohlcv_cache` 前复权 OHLCV；缺失日期不填补、不插值。
- 超额基准：
  - `vs 宇宙`：当日缓存内全部有 `T+1 open` 与 `t+h close` 的板块等权均值；
  - `vs 短名单`：当日 K=30 短名单成员等权均值。
- 不计交易成本、不扣涨跌停不可成交（与 Node 2 探针/闸门消融同口径）。
- 无前视：因子/评分只用 `≤t` 的数据；`t+h` 收益不得回填特征。

## 5. 判定谓词与统计家族（冻结）

### 5.1 硬否决集（数据结论，逐项独立）

候选（`src/got/node6/policy.py::VETO_CANDIDATES`）：

| 键 | 实现位置 | 判定式 |
|---|---|---|
| `g1_negative_catalyst` | `_check_negative_catalyst` | 任一事件 `impact_level≥3` 且 `direction=="negative"` |
| `invalid_data_or_suspended` | Node 2 `candidate_universe` 口径 | <20 根有效 K 线或 `lifecycle.data_status != "ok"`（回归核对） |
| `overheat_admission` | `_classify_all_sectors` / `_resolve_overheat` | `overheat_severity > 0.3`（含组成员继承分支） |
| `crowded_blacklist` | `_check_crowded_blacklist` | 去后缀板块名与 THS 热榜板块精确相同 |
| `anti_top_buy` | `_check_anti_top_buy` | 模糊匹配热榜 ≥3 只，或 ≥2 个合格事件且最早 ≥5 天前 |
| `hard_exclude` | `_is_hard_exclude`（全函数） | `composite<40`，或 `late_stage/mature_exhausted` 且资金/消息 divergent/negative |
| `entry_at_high` | `get_mainline_entry_max_dist` | `_entry_distance > -0.02`（缺省；`GOT_MAINLINE_ENTRY_MAX_DIST` 可关） |

日配对差：

$$\Delta_t = E[r_{t+5} \mid \text{被否决}] - E[r_{t+5} \mid \text{保留}]$$

- `protective`：Δ<0 且 CI95 上界 <0；
- `harmful`：Δ>0 且 CI95 下界 >0；
- `null`：CI 跨 0；
- `inert`：当日零激活或触发事件 <10；
- `insufficient_power`：`effective_days<6` 或 CI 宽度 > MDE。
- **null/inert/insufficient_power 不出处置结论**；处置按 §0 签字表执行，默认保留。

### 5.2 A6 形态（R/G/H）

- 固定 N=10 主读；N∈{5,12} 敏感性；覆盖率 <60% 的交易日不计入主比较。
- R：Node 3 资金项 + Node 4 催化项 + Node 5 情绪项（家族级），等权、缺失 0.5。
- G：A6 每板块 `strength`；A6 只做映射/融合。
- H：R + A6 对 R 的 train 窗残差；残差不稳定（符号翻转或 CI 跨 0）即停止。
- 判定：T+5/T+10 选中集超额 CI 下界最高；接近时按“更少机制”优先 **R > G > H**。

### 5.3 N 网格

- 网格：`{3,5,8,10,12,15,20,30}`；N=30 = 全短名单参照。
- 两层：价格层（581 日，短名单顺序）与证据层（32 日，v3 评分）。
- 指标：top-N 等权前向超额（vs 宇宙、vs 短名单）、胜率。
- 边际定义（两条都报）：
  - `marginal_pick_N` = 第 N 名板块自身的前向超额（逐票口径，主读）；
  - `marginal_grid_N` = `r(top N) − r(前一个网格 N')`（相邻网格差，辅助）。
- 选择规则：
  1. 候选 N = top-N 超额 CI 下界 >0 且胜率不低于前一个网格 N'；
  2. 多个候选取 CI 下界最高；接近取较小 N；
  3. `marginal_pick_N` 转负且 CI 不含 0 → 截断在该名次之前；
  4. 全网格无 CI>0 → 结论“该评分在短名单内无可测宽度收益”，不强行选 N。
- **截断外效度**：显式比较 v3 top-N vs N=30；若截断不再 protective，
  不继承 v1 TOP-N 结论，按本规则重新定 N。

### 5.4 统计家族与多重检验

- 主 horizon：T+5；T+10 为次读，T+20 仅描述。
- BH 家族：否决集 7 项（T+5）；A6 三臂（T+5/T+10 各自家族）；N 网格 8 点（T+5）。
- BH 用 `src/got/backtest_discipline.py::bh_fdr`；主闸门仍看 CI95 下界，
  BH q<0.10 仅作“显著性声明”第二道闸，不得替代 CI 判定。
- Bootstrap：`block_bootstrap_stats`，`block_len=horizon`，`n_bootstrap=2000`，`seed=42`。
- 禁止：看完结果再挑臂/挑 N/挑 horizon/挑样本。

## 6. 总闸门（离线）

- **B0 = 短名单等权**（无 Node 6 精度）；v3 = 新核心。
- 离线闸门：v3 vs B0，T+5/T+10 选中集超额（vs 宇宙）配对差 CI 下界 >0（chosen N），胜率不降。
- **B1 = v2 重建**：仅在 20261116 归档上跑一遍做保真度对账，预期不一致，
  只量化重建误差，**不作闸门**。
- 真实 v2 对比：Phase 4 双跑；v3 必须在真实配对中不劣于 v2
  （CI 下界 >0 为强闸；仅点估计不劣 → 登记并延长影子）。
- 未过闸：不切生产；只在 train 窗按本预注册迭代评分规格，或保留 v2。
- Node 2 召回（quiet8/abs8）单独报告，**不是 v3 闸门**。

## 7. Phase 1 抽样与成本（冻结）

- 原料：`node4_raw_news` 42 日；按市场 regime（bull/bear/transition）与情绪阶段
  （euphoria/optimism/neutral/pessimism/capitulation）分层，抽 **20 日**；
  不足 20 日用全部。抽样用 `seed=42` 的确定性 hash 排序，禁止看完结果换样本。
- 成本：20 日 × 10–13 次 ≈ **200–260 次调用**；全 42 日 ≈ 420–550 次；超预算只跑预注册样本。
- 闸门：`board_attribution_coverage@30 ≥60%`、抽样 `precision ≥80%`（50 对）；
  未达则迭代 prompt/分片，不进入 Node 6 催化剂项。
- LLM 不可用/预算不足 → Phase 1 闸门判“未评估”，不得用 `_match_sector` 冒充 AI 归属。

## 8. 停止规则（冻结）

- 回测脚本/产物必须记录本文 `protocol_sha256`；哈希不符 → 运行作废。
- 任何“看结果后改口径”必须新开追记并保留旧结果，不得覆盖。
- 以下任一触发即停止该臂，不进入 Phase 4：
  - 证据层 `effective_days<6` 且无生产影子数据；
  - A6 覆盖率连续 <60%；
  - v3 候选集为空/证据全缺失/成本超预算；
  - v3 在离线配对中显著劣于 B0（CI 上界 <0）。
- 生产影子连续 10 日跑输 B0/B1 → 停止切换，回 Phase 3 迭代。

## 9. 产物与验收（Phase 0）

| 产物 | 路径 | 状态 |
|---|---|---|
| 本预注册 | `docs/got/plans/GOT_NODE6_V3_PREREGISTRATION_20261118.md` | 已冻结 |
| policy 骨架 | `src/got/node6/policy.py` | `GOT_NODE6_CORE=v2` 缺省；v3 请求降级并告警 |
| 观测字段 | `SectorIntel.selection_source/shortlist_rank/ma60_bias/policy_version`；`UnifiedContext.node6_policy_version/board_identity/unmatched_evidence` | 落 `unified.json` |
| screener 丢弃观测 | `funnel_stats.screener_drop_by_lane` | 落 `meta.json` |
| v2 决策零变化 | `tests/test_node6_v3_phase0.py` 决策投影 golden | 通过即视为 v2 路径冻结 |
| 首个真实 v2 日 | `data/got_daily/20261118/` | `python main.py --got` 产出 |

**Phase 3 产物（2026-11-18 已运行）**：
`scripts/audit_node6_v3_design.py --stage veto|a6|n|compare` →
`data/_replay/node6_v3_{veto,a6,n,compare}.json` +
`docs/got/plans/GOT_NODE6_V3_BACKTEST_REPORT_20261118.md` +
`tests/test_node6_v3_backtest.py`（6 passed）。

## 10. 运行后追记（2026-11-18）

- Phase 2 已实现：`GOT_NODE6_CORE=v3` 生效；缺省仍 `v2`。v3 在 20261118
  真实归档冒烟通过（30 候选、R 模式、position=Node1 `position_limit`）。
- Phase 3 离线已跑：N 全网格 CI 跨 0（不选 N）；否决集全部
  `insufficient_power`；A6 覆盖率均值 42.1%（28/35 日 <60%）；v3−B0 h5
  `null` / h10 `insufficient_power` → **未过总闸，不冻结参数、不切生产**。
- 证据层不足的根因是 v2 生产日不足 + A6 覆盖率低；唯一补足路径是 Phase 4
  生产影子（≥10 个新 v2 交易日），本轮未启动。
- Phase 1 AI 归属代码已落（默认关），20 日 LLM 闸门未跑（预算）。
- 口径未改；本追记仅记录执行状态与结果指针。
