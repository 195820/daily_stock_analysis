# GOT Node 2 Phase 5 预注册（2026-11-16）

> 本文件在扩史窗口运行前写定，冻结臂清单、窗口切分、统计口径与闸门。
> 运行后只回填读数，不改清单；任何事后新增臂必须标注「post-hoc」且不进闸门。

## 1. 窗口

| 窗口 | 区间 | 日源 | 用途 |
|---|---|---|---|
| train | 2026-08-01 ~ 2026-11-14 | `data/got_daily` 归档日（有 `sector.json`） | 原 57 日报告的复现窗 |
| OOS | 2024-06-18 ~ 2026-07-31 | `board_ohlcv_cache` 全交易日 | 扩史新增段（时间上更早，按预注册视作 OOS） |
| combined | 两段并集 | 同上 | 仅作稳健性背景，不作为主闸门 |

扩史缓存：`data/_replay/board_ohlcv_cache.json`（358 板 / 581 交易日 / 2024-06-18 起）。
计划原目标 2024-01 起；mootdx 800 日请求被服务器截断在 581 根，且 2026-11-16 分页探测
120s 超时，故按实际可取范围登记，不伪造更早数据。581 ≥ 400，满足验收下限。

## 2. 臂（主闸门只认 top3 + OOS）

| 臂 | 定义 | 用途 |
|---|---|---|
| `universe` | `_pre_rank_features` 短名单（K=30）→ `strength_score` 降序 top-k | v2 生产路径 |
| `strength` | 全宇宙 `strength_score` 降序 top-k（= `baseline`） | 因子融合的排序贡献 |
| `gated` | heuristic 结构门（close>MA20 ∧ r5>0 ∧ high20_dist>−10%）→ 短名单 → top-k | 粗门对照（非 lane 复刻） |
| `inverse` | 全宇宙 `strength_score` 升序 top-k | 方向验证 |
| `no_te` | 全宇宙权重剔除 `turnover_expansion` 后 top-k | 1b 归因落地 |
| `no_te_rs` | 全宇宙仅 `price_momentum + breadth_health` | 1b 归因落地 |
| `pm_only` | 全宇宙仅 `price_momentum` | 1b 归因落地 |
| `bh_only` | 全宇宙仅 `breadth_health` | 1b 归因落地 |
| `shortlist_eq` | 短名单 30 板等权（随机 top-k 子集的期望） | 排名器 null |
| `anchor_no_tw` | 归档候选（生产锚链）按 `strength_score` top-k | 生产锚链 A/B，仅 train |
| `anchor_tw` | 归档候选按 `strength_score × 归档 time_weight` top-k | 生产锚链 A/B，仅 train |

## 3. 统计

- 收益：T+1 open → T+h close；基准 = 同日全缓存板块等权。
- h ∈ {5, 10, 20}；k ∈ {3, 5}。
- **主区间**：moving-block bootstrap（块长 = h，循环块，2000 次，seed=42），报告
  `n_days` / `n_blocks` / `effective_days = ceil(n/h)`；`date_cluster_bootstrap_ci` 保留为对照。
- 单侧 p：`p_gt0 = P(boot mean ≤ 0)`（正向声明），`p_lt0 = P(boot mean ≥ 0)`（负向声明）。
- **BH-FDR**：每个 split × h 两个家族——
  - IC 家族：4 原始因子 + `composite`（5 项），用 `p_lt0`；
  - 臂家族：所有臂 × k（train 含 anchor 两臂；OOS/combined 不含），用 `p_gt0`。
- 闸门：OOS top3 的 block CI95 下界 > 0 **且** 臂家族 BH q < 0.10。top5 为次级读数。
  未过闸不得进入 Phase 3 新分布基线、不得进 shadow、不得切生产。

## 4. 假设与判定

- H1 beta：若负 spread 只在下跌日显著 → beta/择时；若涨跌日均负 → 反转。
  （原 57 日结论是「上涨日负、下跌日不显著」，扩史窗复核是否复现。）
- H2 TE：`turnover_expansion` 负 IC 在扩史窗 + FDR 后是否仍成立。
- H3 权重臂：任一臂过闸才触发 Phase 3；否则闸门阈值证据仍视为未过期。
- H4 time_weight：代理相位链（冷启动）扩史复核；生产锚链只在 train 归档窗可测。
  `GOT_NODE2_TIME_WEIGHT_RANKING=0` 登记为 **provisional**，复验期限 = 本报告 5c 读数；
  生产锚链不复现负贡献则恢复 `=1`。

## 5. 不做

- 不重跑 LLM 直判（成本；57 日读数按「本样本未检出 alpha（低功效）」降级表述）。
- 不改 `PRE_RANK_K`、不扩 universe、不恢复硬桶、不翻因子符号。
- 不把 `archive` 臂带入扩史（仅在 train 的 anchor A/B 中使用归档）。
