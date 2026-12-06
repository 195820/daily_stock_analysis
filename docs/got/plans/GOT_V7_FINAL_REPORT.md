# GOT v7 最终报告：跨股联动 + T-N 条件交互 + 多日 30m 行为因子

- 日期：2026-12-04
- 预注册：`docs/got/plans/GOT_V7_PREREGISTRATION.md`
- 数据：30m 全市场 5,222 只 / 474 日（`2024-11-25 .. 2026-11-09`）；Discovery 255 日（扣 15 日 Embargo），OOS 204 日（`2026-01-01 .. 2026-11-09`）
- Phase 1 报告：`GOT_V7_PHASE1_REPORT.md`
- Phase 2 报告：`GOT_V7_PHASE2_AMT65.md` / `GOT_V7_PHASE2_AMT130.md`

## 0. 结论

**v7 不进入 13:30 影子/生产，路径按严格双流动性门禁记为 no-go（接近路径 C）。**

| 门禁 | amt65 | amt130 | 裁决 |
| :--- | :---: | :---: | :--- |
| Phase 1 Gate 1 | **FAIL** | 同一发现集 | A/C 无一通过；B 目标格毛超额低于阈值 |
| Phase 2 Gate 2 | **FAIL** | **FAIL** | 无任何 arm/horizon/label 通过 |
| Phase 3 尾部排雷 | **PASS** | **FAIL** | 仅 amt65 通过；amt130 2/4 折不达标 |

- 严格双门禁：**Gate 2 双败 + Phase 3 amt130 败** → 不满足路径 B 的稳健性，按路径 C 停止量价/行为选股迭代。
- 若把标准放宽到 **amt65-only**，Phase 3 是唯一正读数（+2.31pp、MDD 收窄、3/4 折），只能作为**待用户裁决的路径 B 候选**，本轮不宣称、不切影子。
- Arm 2（Phase 1 精简包）未运行：Gate 1 全败，`selected_features=[]`，按预注册只强制 Arm 1；Arm 3 规则臂已跑，仍全败。

## 1. Phase 1：Gate 1 FAIL

选样 255 日 / 1,224,218 合格行。

### 条件 ①：Family A/C 正交多头

| 特征 | H | D10 rank | D10 年化毛超额 | 阈值 | 子折为正 | 判定 |
| :--- | :---: | :---: | ---: | ---: | :---: | :--- |
| `peer_traction_1330` | 15 | 9 | −8.94% | 5.04% | 0/3 | FAIL |
| `ind_leader_spread_1330` | 15 | 9 | −10.19% | 5.04% | 0/3 | FAIL |
| `res_mom_20_5` | 15 | 9 | −5.33% | 5.04% | 0/3 | FAIL |
| `smart_money_q_15d`（已翻转） | 15 | 9 | −5.10% | 5.04% | 1/3 | FAIL |
| `vol_surge_ret_15d` | 15 | 10 | −14.24% | 5.04% | 0/3 | FAIL |
| `info_discreteness_20d` | 15 | 9 | −4.04% | 5.04% | 0/3 | FAIL |
| `path_eff_20d` | 15 | 9 | −4.95% | 5.04% | 0/3 | FAIL |

- 年化口径冻结：`mean_H × 252 / H`；阈值 `1.5 × 0.002 × 252 / H`。
- 除 `vol_surge_ret_15d` 外，D10 均在第 9 桶附近，但**年化毛超额为负**；没有“高因子值=高收益”的多头单调性。
- `smart_money_q_15d` 翻转后仍为负；`vol_surge_ret_15d` 方向相反（IC −0.029），且 D10 最差。

### 条件 ②：Family B 高压缩 × 温和冲击

| H | 目标格覆盖率 | 年化毛超额 | 阈值 | 子折为正 | 判定 |
| :---: | ---: | ---: | ---: | :---: | :--- |
| 10 | 12.52% | 2.74% | 7.56% | 3/3 | FAIL |
| 15 | 12.52% | 2.85% | 5.04% | 3/3 | FAIL |

目标格覆盖充足、子折方向稳定，但毛超额不足成本厚度的 1.5 倍。

### 冗余提示

- `cost_anchor_cross_60d` vs `ret_surprise_1330`：+0.912
- `max_ret_20d` vs `vol_20d`：+0.860

Gate 1 全败 → `selected_features=[]`，`force_arm1=true`。

## 2. Phase 2：Gate 2 FAIL（双流动性门禁）

OOS 204 日；4 个非重叠季度扩张折（Embargo=H）；固定 HGB 参数，不调参；成本 0.20%/0.30%。

### 2.1 amt65：1,399,023 行（OOS 624,032）

Arm 1（12 维全包）：

| H | Label | D10 rank | D10 年化毛超额 | 95% CI 下界 | c1 | c2 | c3 | 总 |
| :---: | :--- | :---: | ---: | ---: | :---: | :---: | :---: | :--- |
| 10 | `L_zscore_excess` | 8 | −18.75% | −1.35% | N | N | N | FAIL |
| 10 | `L_rank` | 3 | −7.64% | −0.76% | N | N | N | FAIL |
| 15 | `L_zscore_excess` | 8 | −15.67% | −1.71% | N | N | N | FAIL |
| 15 | `L_rank` | 2 | −4.25% | −0.70% | N | N | N | FAIL |

- H15 `L_rank` 的 D10 进了前 2 桶，但 D10 年化仍为负、CI 下界 <0、Top50/100 的 Sharpe/Calmar 全负；c1/c2/c3 均失败。
- Top50/100 在 0.20% 成本下 Sharpe 约 **−1.07 .. −0.90**，Calmar 全负。
- Arm 3（无树规则）：所有 H/Label 的 D10 rank=10，全败。
- Arm 2：`selected_features` 为空，跳过。

### 2.2 amt130：911,467 行（OOS 422,470）

Arm 1：

| H | Label | D10 rank | D10 年化毛超额 | 95% CI 下界 | 总 |
| :---: | :--- | :---: | ---: | ---: | :--- |
| 10 | `L_zscore_excess` | 8 | −23.86% | −1.68% | FAIL |
| 10 | `L_rank` | 5 | −15.74% | −1.18% | FAIL |
| 15 | `L_zscore_excess` | 8 | −19.62% | −2.07% | FAIL |
| 15 | `L_rank` | 3 | −10.45% | −1.16% | FAIL |

- 严格档下 D10 更差；Top50/100 Sharpe 约 **−1.24 .. −1.01**，Calmar 全负。
- Arm 3 全 H/Label D10 rank=10；Arm 2 跳过。

### 2.3 Gate 2 失败原因

1. **c1 绝对正效用**：所有 arm/tier 的 Top50/100 Sharpe 与 Calmar 均负。
2. **c2 头部单调与成本厚度**：仅 amt65 H15 `L_rank` 的 D10 进前 2 桶，但 D10 年化 −4.25% < 1.8×成本，CI 下界 <0；其余 D10 rank 3–10。
3. **c3 跨折/回撤/成本压测**：无 arm 同时满足 ≥3/4 折 Sharpe+Calmar 跑赢、MDD 劣化 ≤1.5pp、0.30% 正超额。

**Gate 2 双档全败；无 passing 配置。**

## 3. Phase 3：独立尾部排雷

H=15；剔除综合风险最差 20%；成本 0.20%；不占多头名额。

| 档 | 保留 | 年化超额 | MDD kept / pool | 折内 Sharpe 占优 | 判定 |
| :--- | ---: | ---: | ---: | :---: | :--- |
| amt65 | 80.0% | **+2.31pp** | 25.24% / 27.32% | 3/4（Q1/Q3/Q4） | **PASS** |
| amt130 | ~80% | **+2.06pp** | 29.82% / 31.53% | 2/4（Q1/Q4） | **FAIL** |

- 两个档的绝对年化仍为负（amt65 kept −23.82%，pool −26.14%；amt130 kept −28.57%，pool −30.63%）；Phase 3 是**相对改善**，不是绝对正收益策略。
- amt130 在 4 折中仅 2 折 Sharpe 占优，未达 3/4；因此不能把“尾部排雷”当作跨流动性稳健结论。

## 4. 三叉路裁决

- **Gate 1 FAIL**：A/C 无多头单调性；B 目标格毛超额不足。
- **Gate 2 FAIL（amt65 + amt130）**：纯交易多头 Top-K 无可用性；不启动 13:30 影子。
- **Phase 3**：amt65 单独 PASS，amt130 FAIL；严格双门禁下 **路径 B 不成立**。
- **裁决：路径 C（严格口径）**：停止 30m/日线纯交易选股迭代；不再开 v8 量价/行为衍生实验。若用户明确接受 amt65-only，可另立“宽基底仓 + 尾部排雷”的路径 B 影子预注册；本轮不默认切换。
- 生产/影子链路零改动；所有产物在 `data/_replay/**`。

## 5. 交付物

| 类型 | 路径 |
| :--- | :--- |
| 预注册 | `docs/got/plans/GOT_V7_PREREGISTRATION.md` |
| 特征/行业/面板 | `src/got/v7/{features,industry,data}.py` |
| 构建/审计 | `scripts/build_v7_features.py`、`scripts/audit_v7_phase1_discovery.py`、`scripts/audit_v7_phase2_oos.py` |
| 单测 | `tests/test_v7_{features,industry,data}.py`（45 passed）；v6 回归 41 passed |
| 面板 | `data/_replay/v7_panel.parquet`（2,433,045 行 / 5,222 只 / 474 日） |
| Phase 1 | `data/_replay/v7_intraday_1330_phase1.json` + `GOT_V7_PHASE1_REPORT.md` |
| Phase 2 amt65 | `data/_replay/v7_intraday_1330_phase2_amt65.json` + `GOT_V7_PHASE2_AMT65.md` |
| Phase 2 amt130 | `data/_replay/v7_intraday_1330_phase2_amt130.json` + `GOT_V7_PHASE2_AMT130.md` |

## 6. 口径与限制

- 30m 路由；没有 13:35–13:45 独立 bar，入场用覆盖该窗口的 14:00 bar VWAP 代理。
- 全量面板由 warning 修复前的等价实现构建（2,433,045 行）；随后 `np.divide` 仅抑制除零 warning，数值等价，未重跑 56 分钟全量构建。
- 30m Parquet OHLC 已前复权；bar VWAP 用 `amount/volume × adj_factor`；C 窗口严格 T 日 13:30 截止。
- 行业使用 `data/_replay/_v5_tdx_parts/tdxhy.cfg` 静态快照（非历史 PIT）；报告已披露前视风险。
- 年化统一 `mean_H × 252 / H`，与 Gate 1/2 成本阈值同尺度；不复用 v6 `×252`。
- 双流动性：Gate 2 分别在 `tier_amt65` 与 `tier_amt130` 上完整跑；两档均失败。
- Phase 3 是相对 pool EW 的尾部改善，绝对收益为负。
- 5m 全市场未用于本轮；5m 仅 500 只探针。
- 全部离线、零 LLM、零网络、未读取 `.env`。

## 7. 复现

```bash
PY=D:/ProgramData/miniconda3/envs/daily_stock_analysis/python.exe

$PY scripts/build_v7_features.py --out data/_replay/v7_panel.parquet

$PY scripts/audit_v7_phase1_discovery.py \
  --panel data/_replay/v7_panel.parquet \
  --out data/_replay/v7_intraday_1330_phase1.json \
  --report docs/got/plans/GOT_V7_PHASE1_REPORT.md

$PY scripts/audit_v7_phase2_oos.py \
  --panel data/_replay/v7_panel.parquet \
  --phase1 data/_replay/v7_intraday_1330_phase1.json \
  --out data/_replay/v7_intraday_1330_phase2_amt65.json \
  --report docs/got/plans/GOT_V7_PHASE2_AMT65.md

$PY -c "import sys; sys.path.insert(0,'.'); import scripts.audit_v7_phase2_oos as m; m.UNIVERSE_COLUMN='tier_amt130'; raise SystemExit(m.main(['--panel','data/_replay/v7_panel.parquet','--phase1','data/_replay/v7_intraday_1330_phase1.json','--out','data/_replay/v7_intraday_1330_phase2_amt130.json','--report','docs/got/plans/GOT_V7_PHASE2_AMT130.md']))"
```
