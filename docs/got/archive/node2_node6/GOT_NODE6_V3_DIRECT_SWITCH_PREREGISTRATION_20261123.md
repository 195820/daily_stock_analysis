# GOT Node 6 v3 直接切换预注册（2026-11-23）

> 性质：**冻结的判定协议**。本文件在运行 `veto_aperture / a6_live / attr / portfolio`
> 正式读数之前写定；此后只追加“执行追记”，不修改判定条款与阈值。
> 机读阈值：`GOT_NODE6_V3_DIRECT_SWITCH_THRESHOLDS_20261123.json`（同目录）。
> 协议哈希：对**本文件**取 `sha256`；阈值哈希：对阈值 JSON 取 `sha256`。两者写入
> 每个 stage JSON；哈希不符 → 本次运行作废（`invalid`），不进入判定。
> 上游：`GOT_NODE6_V3_DIRECT_SWITCH_IMPL_20261123.md`。旧预注册
> `GOT_NODE6_V3_PREREGISTRATION_20261118.md` 正文不改；其 §3/§6/§7 的
> 生产影子与 v2 配对条款由本文件覆盖。

## 1. 基准与臂

| 项 | 定义 |
|---|---|
| 主基准 B0 | 孔径前 30（K=30，`_pre_rank_features` 顺序）等权；组合级使用同一 `pos_t` 现金缩放 |
| 第二基准 | 全宇宙等权（只作描述，不作判定） |
| v2 臂 | **不存在**。不做 v3−v2、不引用 v1/v2 闸门消融读数 |
| 主臂 G | A6 孔径现场回放（`data/_replay/node6_v3_a6/`），覆盖率 ≥60% 的纳入日 |
| 兜底臂 R | 日历催化（无 A6、无 AI 归属），从 `portfolio` 的 N 网格读取 |
| 条件臂 R+AI | AI 归属优先（`node4_attribution_price_prefilter`），仅归属 20 日闸门通过后启用 |
| H 臂 | 默认不启动；未纳入本次判定 |
| 孔径敏感性 | K30 vs 全 `features`：只诊断，不作生产候选，不参与判定 |

## 2. 证据与口径

- 证据日：`data/got_daily/YYYYMMDD/` 同时存在 `agent_glue.json` 与 `unified.json` 的 36 日。
- 价格：`board_ohlcv_cache`；T+1 open → T+h close；h5 主读，h10 稳健，h20 仅描述。
- 评分：R = `capital/catalyst/sentiment` 等权（缺失 0.5、固定分母、覆盖率下限 0.60）；
  G = `a6_strength`；H = R + `a6_residual`（未启动）。
- 催化项顺序：AI 归属证据 > 日历；AI 单条得分 `impact/3 × confidence × relevance`，
  正面取最大、负面取最大，映射 `0.5 + (正−负)/2`。
- 情绪项：归一化精确名/家族或身份准入匹配；禁止裸子串。
- 身份准入：`Match.admitted`（置信度 ≥0.75）；substring 0.4 只诊断。
- 否决：主判定包 `risk_only`（g1/invalid/overheat/anti_top_buy/entry_at_high）；
  `no_veto`/`full` 只作敏感性；per-gate 只描述。
- 成本：主判定 0 成本；0.1% / 0.2% 往返作稳健性；成本后点估计必须 >0。
- 组合级：`r_v3 = pos_t × mean(selected) + (1−pos_t)×0`；B0 同 `pos_t`；
  回撤用非重叠 h5 块复利路径。

## 3. N 冻结规则（机械执行）

N 网格 `{3,5,8,10,12,15,20,30}`；N=10 为主读。从最小 N 起连续判定：

1. h5 选中集超额 vs B0 的 block CI95 下界 > 0；
2. 逐票胜率 ≥ 55%；
3. marginal_pick（第 N 名）均值 ≥ 0；
4. 与前一网格相比：均值不降、胜率不降。

第一处失败即停止；链上最后一个 N 为冻结 N。无 N 过线 → `hold`，不得事后换 N。

## 4. 判定阈值（冻结）

| 指标 | 阈值 |
|---|---|
| 纳入日 | ≥10；`effective_days ≥6` |
| 证据覆盖（G / R+AI） | ≥60% |
| 逐票胜率 h5/h10 | ≥55% |
| 日组合胜率 h5/h10 | ≥55% |
| 选中集超额 h5 | 均值 >0 且 CI95 下界 >0 |
| 选中集超额 h10 | 均值 ≥0 |
| 时间块一致性 | 3 块中 ≥2 块超额 >0；最差块 ≥ −1.0pp |
| 组合级超额（主 N） | 均值 >0 且 CI95 下界 >0 |
| 组合最大回撤 | 不劣于 B0 超过 2pp |
| 成本后（0.1%） | 点估计 >0 |
| 评分 tie rate | <50% 恰为 0.5 |

统计：moving-block bootstrap 2000 次、seed=42、block_len=h；报告
`n_days/n_blocks/effective_days/MDE`。

## 5. 判定顺序与停止规则

1. 数据有效性：协议哈希 / 阈值哈希 / 阶段产物齐全；否则 `invalid`。
2. 组合阶段 `status=ok`，且 N 冻结成功；否则 `hold`（`no_n_passes`）。
3. 主臂：G 先判；G `status != ok` 且属“覆盖率/纳入日不足”时，按兜底臂 R 判定。
4. 主臂指标全过 → 组合级；任一硬失败 → `hold`。
5. 任何“看结果后改阈值/N/臂/样本” → 本次作废。

停止规则：

- 哈希不符、stage 缺失、样本日不足、覆盖率不足 → 不解释为策略失败。
- A6 覆盖率 <60% 或纳入日 <10 → G `insufficient_power`，转 R 兜底。
- 归属闸门不过（<20 日 / 覆盖 <60% / invalid ≥5% / day_void ≥10%）→ R+AI `not_evaluated`，不扩 42 日。
- 主臂 `v3−B0` CI95 上界 <0 → 立即停止该臂，不调 N/veto 救。

## 6. 直接切换协议（判定为 `switch` 时）

1. `GOT_NODE6_CORE` 未设置 → v3；`=v2` 一键回滚。
2. 写死判定胜出 arm 的 `scoring_mode`、冻结 N、`veto_pack`；删除 `pending`。
3. 归档 `node6_v3_meta` 必须含：`policy_snapshot / veto_pack / coverage_by_term /
   tie_rate / aperture_codes / selection_rank`。
4. 监控（非影子）：每日 `node6_v3_meta` + T+5 事后收益；5 日滚动
   `v3−B0 < −2.0pp`、日胜率 <40%、覆盖 <40% 连续 3 日、归档缺字段 → 回滚 v2。
5. 不新增 `*_SHADOW`、不做双决策。

## 7. 失败路径（判定为 `hold` 时）

保持 `GOT_NODE6_CORE=v2` 缺省；报告必须列出每个失败指标，并回答：
评分无信息（tie/IC）、证据覆盖不足、N 无宽度、组合回撤、还是孔径召回上限。
下一轮只允许在预注册范围内改一项（评分供数 / 评分聚合 / Node 2 召回），不得事后改阈值。

## 8. 产物与哈希

| 产物 | 路径 |
|---|---|
| 否决 K30 | `data/_replay/node6_v3_veto_aperture.json` |
| A6 回放 | `data/_replay/node6_v3_a6/YYYYMMDD.json` |
| A6 读数 | `data/_replay/node6_v3_a6_live.json` |
| 归属读数 | `data/_replay/node6_v3_attr.json` |
| 组合 | `data/_replay/node6_v3_portfolio.json` |
| 判定 | `data/_replay/node6_v3_direct_switch.json` |

`sha256(本文件)` 与 `sha256(阈值 JSON)` 写入以上每个 stage JSON 与判定 JSON。
