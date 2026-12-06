# GOT Node 2 短名单主键转正：c_ma60_bias（2026-11-18）

> 性质：**生产排序键变更 + 事后验证**（非影子态）。用户 2026-11-18 裁决：
> 「6f 停止，按之前最优解 `c_ma60_bias` 做转正」。本文是这次转正的完整版本记录，
> 关联 [`GOT_NODE2_FACTOR_HORIZON_REPORT_20261117.md`](GOT_NODE2_FACTOR_HORIZON_REPORT_20261117.md) §8
> 与 [`../../verification.md`](../../verification.md) 2026-11-18 条。

## 0. 结论

- **6f 组合阶梯停止**：6f.1 的 Node 2 召回增量闸 0/25，6f.2–4 不启动。
- **转正对象**：审计键 `c_ma60_bias`（生产键 `ma60_bias = close/ma60-1`），
  作为 `AggregatorNode._pre_rank_features` 的缺省短名单主键。
- **过闸口径**：Node 2-only —— OOS 召回配对差 CI95 下界>0 **且** BH q<0.10；
  `c_ma60_bias` 在 N=5/10/15/20 均过闸，N=20 最强 +10.93pp、q=0.0087。
- **不是 80% 总验收**：绝对 OOS 召回 N=5 **32.23%**、N=20 **29.40%**，仍远低于
  80%；top5 选中集超额 N=20 **−0.74%** [−3.35,1.88]，归 Node 6 观察。
- **回滚**：`GOT_NODE2_MA60_RANKING=0` 完全恢复旧 `strength_score + PRE_RANK_FACTORS`
  等权融合；缺省 `1` 生效。

## 1. 证据

来源：`GOT_NODE2_FACTOR_HORIZON_REPORT_20261117.md` §4.2（358 板 × 581 日；
train 58 / OOS 516；θ_N=8%×sqrt(N/5)；block bootstrap 2000 次、块长=N、seed=42）。

| N | OOS 召回 | Δ vs 旧融合 | Δ CI95 | BH q | top5 超额 |
|---:|---:|---:|---|---:|---:|
| 5 | 32.23% | +7.85pp | [+3.78,+12.13] | 0.0087 | −0.37% [−1.08,+0.34] |
| 10 | 28.32% | +8.98pp | [+4.55,+13.29] | 0.0087 | −0.60% [−2.08,+0.85] |
| 15 | 27.98% | +9.88pp | [+4.51,+14.99] | 0.0087 | −0.69% [−2.74,+1.51] |
| 20 | **29.40%** | **+10.93pp** | **[+5.47,+16.45]** | **0.0087** | −0.74% [−3.35,+1.88] |
| 40 | 22.05% | +4.62pp | [+0.52,+8.80] | 0.1072 | −1.44% [−5.22,+2.93] |

- N=5/10/15/20 通过 Node 2-only 闸；N=40 的 q=0.1072>0.10，不纳入。
- 生产不绑定 horizon；上表用于说明 N=5–20 同向、N=20 最强，不是生产参数。
- top5 超额为 Node 6 口径，**不参与 Node 2 闸门**；它的负值保留为风险项。

## 2. 设计裁决

### 2.1 为什么是单因子主键，而不是 5 因子 blend

审计的 +10.93pp 是「**单因子 `c_ma60_bias` top30** vs 旧 4 因子 `_pre_rank_features`」
的配对差，不是「把 `ma60_bias` 加进旧 blend 后」的读数。

| 方案 | 能否复现审计读数 | 结论 |
|---|---|---|
| **单因子主键**（本次） | 是，按审计臂直接排序 | 采用；改动明确、零权重拟合 |
| `PRE_RANK_FACTORS` 追加一项（5 因子等权） | 未验证；1/5 权重会稀释 | 未采用；需另立离线 blend 探针 |
| 塞进 `STRENGTH_WEIGHTS` | 否，且与 `PRE_RANK_FACTORS` 双重计权 | 禁止；`constants.py` 注释已有约束 |

**已知偏离**：最小改动本可以是「`PRE_RANK_FACTORS` 加一项、Node 6 逻辑零改动」；
本次为了让 `strength_score` 退出短名单排序，新增了 primary 路径。理由：
旧 4 维强度在历史回测中方向为负或 null，保留它会稀释单因子审计臂；
`strength_score` 仍保留给下游分组/角色/打分，不是删除。

### 2.2 影子纪律

项目常规是「新信号默认 shadow，积读数再转正」。本次是 **用户明示裁决直接转正**，
性质同 2026-10-27 H1/H2/H3、2026-10-20 D3/ACTIVE 的「跳过影子纪律」先例：
- 登记为**事后验证**，不伪称已过影子期；
- 保留 `GOT_NODE2_MA60_RANKING=0` 一键回退；
- 生产观察 **≥10 个有效交易日**后再评估是否维持。

### 2.3 缺失与回退

- `ma60_bias` 只在 ≥60 根有效收盘、窗口无 NaN、均值>0 时写入；
  不足 60 根/异常 → 缺失，不伪造 0。
- 有主键的板块排在前面；主键缺失的板块由旧
  `strength_score + PRE_RANK_FACTORS` 融合补足，不丢板块。
- 全池无主键 → 完全回退旧融合。

## 3. 实现

| 文件 | 改动 |
|---|---|
| `src/got/node2/features.py` | 新增 `_calc_ma60_bias(df)`（`close/mean(close[-60:])-1`） |
| `src/got/node2/engine.py` | `SectorDetail.indicators["ma60_bias"]` 写入 |
| `src/got/node2/constants.py` | `PRE_RANK_PRIMARY_FACTOR="ma60_bias"`；旧 `PRE_RANK_FACTORS` 保留作回退 |
| `src/got/nodes/aggregator.py` | `_pre_rank_features` 缺省主键路径 + `_legacy_pre_rank_features` 回退 + `GOT_NODE2_MA60_RANKING` |
| `.env.example` | 开关与回滚说明 |
| `tests/test_node2_features.py` | 60 根/NaN 边界 + `_analyze_single_sector` 输出集成 |
| `tests/test_node6_feature_consumption.py` | 主键排序、缺失回退、开关关闭 |

短名单顺序：

```
有 ma60_bias 的板块：按 ma60_bias 原始值降序（同值按 code）
不足 k：其余板块按旧 strength+PRE_RANK_FACTORS 等权融合补足
全部缺失：旧融合
```

## 4. 验证

- Node 2 闸门 13 文件：**211 passed**。
- 相邻受影响 5 文件：**161 passed**。
- `tests/test_aggregator_run_smoke.py`：**2 passed**。
- 实际 `_analyze_single_sector` 冒烟：60 根合成 K 线输出 `ma60_bias=0.12317`，接线正常。
- 未重跑 531s 的 factor×horizon 全量：本次复用其预注册读数；新增代码只测接线、
  排序和回退，不改变原审计因子定义。

## 5. 风险与监测

1. **80% 未达**：本次转正只代表「Node 2 召回增量闸后的最佳可用排序键」，
   80% 前提重谈/成分股回补仍待裁决。
2. **top5 alpha 为负**：N=20 −0.74% [−3.35,1.88]；若 Node 6 top3/top5 超额
   相对旧融合连续 ≥10 个有效交易日显著跑输，回退 `GOT_NODE2_MA60_RANKING=0`
   并重开因子裁决。
3. **覆盖率**：<60 根板块走回退；若主键覆盖率持续偏低，需评估是否改为
   「主键 + 旧融合」的 blend 变体（该变体尚未离线验证）。
4. **blend 未测**：`ma60_bias` 加入 5 因子等权的召回/超额未跑；不得用本次
   单因子读数给 blend 背书。
5. **事后选择**：6f 停止后才选择单因子最优臂，存在选择偏差；本记录保留
   审计报告原 0/260 三条件结论，不用它反推「已验收」。

## 6. 关联记录

- 预注册：`GOT_NODE2_FACTOR_HORIZON_PREREGISTRATION_20261117.md`
- 探针报告：`GOT_NODE2_FACTOR_HORIZON_REPORT_20261117.md`（§8 后续裁决）
- 组合阶梯：`GOT_NODE2_COMBINATION_BLOCK_EQUAL_REPORT_20261117.md`（`stop_6f1`）
- 决策登记：`../../verification.md` 2026-11-18 条
- 变更日志：`../../../CHANGELOG.md` `[Unreleased]`
